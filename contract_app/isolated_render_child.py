"""Offline renderer entrypoint. Invoked only inside the restricted per-document image."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import resource
import signal
import selectors
import struct
import subprocess
import sys
import tempfile
import time


def emit(value, data=b''):
    header = json.dumps(value, separators=(',', ':')).encode()
    sys.stdout.buffer.write(struct.pack('>I', len(header)) + header + data)
    sys.stdout.buffer.flush()


def main():
    from PIL import Image, __version__ as encoder_version
    from .pdf_policy import validate_pdf, PdfPolicyError
    signal.signal(signal.SIGALRM, lambda *_: os._exit(124))
    started=time.monotonic()
    signal.alarm(20)
    resource.setrlimit(resource.RLIMIT_AS, (768*1024*1024,)*2)
    resource.setrlimit(resource.RLIMIT_CPU, (15,290))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64,)*2)
    data = Path('/input.pdf').read_bytes()
    if len(data)>50*1024*1024: raise ValueError('preview_resource_limit')
    result = validate_pdf(data, policy='pdf-isolated-pages-v1')
    resource.setrlimit(resource.RLIMIT_CPU,(290,290))
    signal.alarm(max(1,int(300-(time.monotonic()-started))))
    count = result['pages']
    limiter = "import os,resource,sys;resource.setrlimit(resource.RLIMIT_CPU,(20,20));resource.setrlimit(resource.RLIMIT_AS,(768*1024*1024,)*2);resource.setrlimit(resource.RLIMIT_FSIZE,(32*1024*1024,)*2);os.execv(sys.argv[1],sys.argv[1:])"
    def run(args, capture=False):
        process = subprocess.Popen([sys.executable,'-c',limiter,*args], stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True,
            env={'PATH':os.defpath,'LANG':'C','OMP_THREAD_LIMIT':'1'})
        try:
            if capture:
                selector=selectors.DefaultSelector();selector.register(process.stdout,selectors.EVENT_READ)
                chunks=[];total=0;deadline=time.monotonic()+30
                try:
                    while True:
                        if time.monotonic()>deadline:raise subprocess.TimeoutExpired(args,30)
                        if not selector.select(.2):continue
                        chunk=os.read(process.stdout.fileno(),65536)
                        if not chunk:break
                        total+=len(chunk)
                        if total>1024*1024:
                            os.killpg(process.pid,signal.SIGKILL);process.wait();raise ValueError('preview_output_invalid')
                        chunks.append(chunk)
                    process.wait(timeout=max(.1,deadline-time.monotonic()));output=b''.join(chunks)
                finally:selector.close();process.stdout.close()
            else: output,_=process.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid,signal.SIGKILL);process.wait();raise ValueError('preview_timeout') from None
        if process.returncode:
            raise ValueError('preview_resource_limit' if process.returncode<0 else 'preview_render_failed')
        return output
    info=run(['/usr/bin/pdfinfo','/input.pdf'],True)
    match=re.search(rb'^Pages:\s+(\d+)\s*$',info,re.M)
    if not match or int(match.group(1))!=count:raise ValueError('preview_output_invalid')
    version=subprocess.run(['/usr/bin/pdftoppm','-v'],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=5,check=True).stdout
    match=re.search(rb'pdftoppm version ([0-9.]+)',version)
    if not match or encoder_version!='12.3.0':raise ValueError('preview_render_failed')
    emit({'kind':'document','page_count':count,'renderer_version':match.group(1).decode(),
          'encoder_version':encoder_version,'validation_metadata':result['validation_metadata']})
    total=0
    with tempfile.TemporaryDirectory(prefix='pages-') as tmp:
        folder=Path(tmp)
        for number in range(1,count+1):
            prefix=folder/'page'
            run(['/usr/bin/pdftoppm','-f',str(number),'-l',str(number),'-singlefile','-scale-to','2400','-png','/input.pdf',str(prefix)])
            path=folder/'page.png'
            if list(folder.iterdir())!=[path] or path.is_symlink() or path.stat().st_size>32*1024*1024:raise ValueError('preview_output_invalid')
            with Image.open(path) as im:
                if im.format!='PNG' or not 0<im.width<=2400 or not 0<im.height<=2400 or im.width*im.height>8000000:raise ValueError('preview_output_invalid')
                out=io.BytesIO();im.convert('RGB').save(out,format='PNG',compress_level=6,optimize=False)
                png=out.getvalue();total+=len(png)
                if len(png)>32*1024*1024 or total>100*1024*1024:raise ValueError('preview_resource_limit')
                emit({'kind':'page','page':number,'width':im.width,'height':im.height,'byte_size':len(png),'sha256':hashlib.sha256(png).hexdigest()},png)
            path.unlink()
        if list(folder.iterdir()):raise ValueError('preview_output_invalid')
    emit({'kind':'done'})


if __name__=='__main__':
    try:main()
    except Exception as exc:
        allowed={'active_content','pdf_structure_unsupported','malformed_document','pdf_structure_limit','pdf_revision_limit','page_limit','encrypted_document','parser_failed','preview_timeout','preview_resource_limit','preview_render_failed','preview_output_invalid'}
        code=getattr(exc,'code',str(exc));emit({'kind':'error','code':code if code in allowed else 'preview_render_failed'})
        sys.exit(1)
