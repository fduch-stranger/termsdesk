"""Local host controller for a per-document, credential-free Docker renderer."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import struct
import subprocess
import tempfile
import time
import uuid
import zlib

POLICY='pdf-isolated-pages-v1'
LABEL='termsdesk.isolated-renderer=1'

class PreviewFailure(ValueError):
    def __init__(self,code):self.code=code;super().__init__(code)


def verify_png(data,width,height):
    """Validate bounded RGB PNG framing, CRCs and decoded scanline extent, without image libraries."""
    if not data.startswith(b'\x89PNG\r\n\x1a\n') or len(data)>32*1024*1024:raise PreviewFailure('preview_output_invalid')
    pos=8;types=[];compressed=[]
    while pos<len(data):
        if pos+12>len(data):raise PreviewFailure('preview_output_invalid')
        length=struct.unpack('>I',data[pos:pos+4])[0];kind=data[pos+4:pos+8];end=pos+12+length
        if end>len(data):raise PreviewFailure('preview_output_invalid')
        value=data[pos+8:pos+8+length];crc=struct.unpack('>I',data[end-4:end])[0]
        if zlib.crc32(kind+value)&0xffffffff!=crc:raise PreviewFailure('preview_output_invalid')
        types.append(kind)
        if kind==b'IHDR':
            if length!=13 or struct.unpack('>IIBBBBB',value)!=(width,height,8,2,0,0,0):raise PreviewFailure('preview_output_invalid')
        elif kind==b'IDAT':compressed.append(value)
        elif kind==b'IEND':
            if value:raise PreviewFailure('preview_output_invalid')
        else:raise PreviewFailure('preview_output_invalid')
        pos=end
    if not types or types[0]!=b'IHDR' or types[-1]!=b'IEND' or any(t!=b'IDAT' for t in types[1:-1]) or len(types)<3:raise PreviewFailure('preview_output_invalid')
    if type(width)!=int or type(height)!=int or not 0<width<=2400 or not 0<height<=2400:raise PreviewFailure('preview_output_invalid')
    expected=(width*3+1)*height
    try:
        decoder=zlib.decompressobj();raw=decoder.decompress(b''.join(compressed),expected+1)
    except zlib.error:raise PreviewFailure('preview_output_invalid') from None
    if len(raw)!=expected or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail or any(raw[i] not in range(5) for i in range(0,expected,width*3+1)):raise PreviewFailure('preview_output_invalid')


class Reader:
    def __init__(self,pipe,deadline,progress):
        self.pipe=pipe;self.deadline=deadline;self.progress=progress;self.buffer=bytearray();self.last=0
        self.selector=selectors.DefaultSelector();self.selector.register(pipe,selectors.EVENT_READ)
    def read(self,n):
        while len(self.buffer)<n:
            now=time.monotonic()
            if now>self.deadline:raise PreviewFailure('preview_timeout')
            if self.progress and now-self.last>=5:self.progress();self.last=now
            if not self.selector.select(min(.2,self.deadline-now)):continue
            data=os.read(self.pipe.fileno(),min(65536,n-len(self.buffer)))
            if not data:raise PreviewFailure('preview_output_invalid')
            self.buffer.extend(data)
        result=bytes(self.buffer[:n]);del self.buffer[:n];return result
    def frame(self):
        n=struct.unpack('>I',self.read(4))[0]
        if not 1<=n<=65536:raise PreviewFailure('preview_output_invalid')
        try:obj=json.loads(self.read(n))
        except (ValueError,UnicodeError):raise PreviewFailure('preview_output_invalid') from None
        if not isinstance(obj,dict):raise PreviewFailure('preview_output_invalid')
        if obj.get('kind')=='error':
            codes={'active_content','pdf_structure_unsupported','malformed_document','pdf_structure_limit','pdf_revision_limit','page_limit','encrypted_document','parser_failed','preview_timeout','preview_resource_limit','preview_render_failed','preview_output_invalid'}
            raise PreviewFailure(obj.get('code') if obj.get('code') in codes else 'preview_render_failed')
        return obj


def build_preview(data,evidence_root,progress=None):
    from django.conf import settings
    from .ingestion import Candidate,retain_blob
    image=settings.PDF_RENDER_IMAGE
    docker=shutil.which('docker')
    if not docker or not re.fullmatch(r'sha256:[0-9a-f]{64}',image):raise PreviewFailure('preview_render_failed')
    if len(data)>50*1024*1024:raise PreviewFailure('preview_resource_limit')
    root=Path(evidence_root)
    if not root.is_dir() or root.is_symlink():raise PreviewFailure('preview_render_failed')
    env={'PATH':os.defpath,'HOME':str(Path.home())}
    def invoke(args,timeout=10,check=True):
        return subprocess.run([docker,*args],env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=timeout,check=check)
    try:
        endpoint=os.environ.get('DOCKER_HOST')
        if endpoint is None:endpoint=invoke(['context','inspect','--format','{{.Endpoints.docker.Host}}']).stdout.decode().strip()
        if not endpoint.startswith('unix:///'):raise PreviewFailure('preview_render_failed')
        env['DOCKER_HOST']=endpoint
        actual=invoke(['image','inspect',image,'--format','{{.Id}}']).stdout.decode().strip()
        if actual!=image:raise PreviewFailure('preview_render_failed')
        fd=os.open(Path(tempfile.gettempdir())/f'termsdesk-render-{os.getuid()}.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'w') as lock:
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise PreviewFailure('preview_resource_limit') from None
            stale=invoke(['ps','-aq','--filter','label='+LABEL]).stdout.decode().split()
            if any(not re.fullmatch('[0-9a-f]{12,64}',x) for x in stale):raise PreviewFailure('preview_render_failed')
            for ident in stale:invoke(['rm','-f',ident])
            if shutil.disk_usage(root).free<512*1024*1024 or shutil.disk_usage(tempfile.gettempdir()).free<512*1024*1024:raise PreviewFailure('preview_resource_limit')
            with tempfile.TemporaryDirectory(prefix='df-preview-') as tmp:
                source=Path(tmp)/'input.pdf';source.write_bytes(data);source.chmod(0o444)
                name='df-render-'+uuid.uuid4().hex
                command=[docker,'run','--name',name,'--label',LABEL,'--pull=never','--network','none','--read-only','--user','10001:10001','--cap-drop','ALL','--security-opt','no-new-privileges','--pids-limit','64','--memory','1g','--memory-swap','1g','--cpus','1','--tmpfs','/tmp:rw,nosuid,nodev,size=256m,uid=10001,gid=10001','--mount',f'type=bind,src={source},dst=/input.pdf,readonly',image,'python','-m','contract_app.isolated_render_child']
                process=subprocess.Popen(command,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
                reader=Reader(process.stdout,time.monotonic()+310,progress)
                try:
                    header=reader.frame();count=header.get('page_count')
                    if header.get('kind')!='document' or type(count)!=int or not 1<=count<=300:raise PreviewFailure('preview_output_invalid')
                    pages=[];total=0
                    for number in range(1,count+1):
                        item=reader.frame();size=item.get('byte_size')
                        if item.get('kind')!='page' or item.get('page')!=number or type(size)!=int or not 0<size<=32*1024*1024:raise PreviewFailure('preview_output_invalid')
                        total+=size
                        if total>100*1024*1024:raise PreviewFailure('preview_resource_limit')
                        png=reader.read(size)
                        if hashlib.sha256(png).hexdigest()!=item.get('sha256'):raise PreviewFailure('preview_output_invalid')
                        verify_png(png,item.get('width'),item.get('height'))
                        retain_blob(Candidate('derived.png',png,item['sha256'],'image/png'),root)
                        pages.append({key:item[key] for key in ('page','sha256','byte_size','width','height')})
                    if reader.frame()!={'kind':'done'}:raise PreviewFailure('preview_output_invalid')
                    if process.wait(timeout=10)!=0 or process.stdout.read(1):raise PreviewFailure('preview_render_failed')
                    metadata=header['validation_metadata']
                    if metadata.get('parser_version')!='6.19.0' or header.get('encoder_version')!='12.3.0':raise PreviewFailure('preview_output_invalid')
                    manifest = {'schema_version':1,'source_sha256':hashlib.sha256(data).hexdigest(),'profile':POLICY,
                        'parser_version':metadata['parser_version'],'renderer_version':header['renderer_version'],'image_digest':image,
                        'encoder_version':header['encoder_version'],'render_settings':{'scale_to':2400,'format':'RGB PNG','compress_level':6},
                        'attachment_count':metadata['attachment_count'],'encoded_attachment_bytes':metadata['encoded_attachment_bytes'],
                        'page_count':count,'pages':pages,'validation_metadata':metadata}
                    from .preview_storage import validate_manifest, PreviewIntegrityError
                    try: validate_manifest(manifest,manifest['source_sha256'],count)
                    except PreviewIntegrityError: raise PreviewFailure('preview_output_invalid') from None
                    return manifest
                except PreviewFailure as exc:
                    if exc.code == 'preview_output_invalid':
                        try: exit_code=process.wait(timeout=1)
                        except subprocess.TimeoutExpired: exit_code=None
                        if exit_code == 124: raise PreviewFailure('preview_timeout') from None
                        if exit_code == 137: raise PreviewFailure('preview_resource_limit') from None
                    raise
                finally:
                    reader.selector.close()
                    try: invoke(['rm','-f',name],check=True)
                    finally:
                        if process.poll() is None:process.kill()
                        try: process.wait(timeout=10)
                        finally: process.stdout.close()
    except PreviewFailure:raise
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):raise PreviewFailure('preview_render_failed') from None
