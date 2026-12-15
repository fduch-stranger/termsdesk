from django.http import JsonResponse
from django.shortcuts import redirect

class AccountBoundaryMiddleware:
    def __init__(self,get_response): self.get_response=get_response
    def __call__(self,request):
        public=request.path in {"/login/","/health/live/","/health/ready/"} or request.path.startswith("/static/")
        if not public and not request.user.is_authenticated:
            if request.path.startswith("/api/"): return JsonResponse({"code":"unauthenticated","message":"Sign in required","field_errors":{},"correlation_id":"authentication"},status=401)
            return redirect("/login/")
        response=self.get_response(request)
        if not request.path.startswith("/static/"):
            response["Cache-Control"]="no-store"
        response["Content-Security-Policy"]="default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-src 'self'; worker-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"
        if request.path.startswith('/documents/') and request.path.endswith('/preview/'):
            response['Content-Security-Policy'] = (
                "default-src 'self'; script-src 'self'; worker-src 'self'; connect-src 'self'; "
                "font-src 'self' data:; img-src 'self' data: blob:; style-src 'self'; object-src 'none'; "
                "base-uri 'none'; frame-ancestors 'self'; form-action 'self'; media-src 'none'"
            )
        if response.get('Content-Type', '').split(';')[0] == 'application/pdf':
            response['Content-Security-Policy'] = "default-src 'none'; object-src 'self'; frame-ancestors 'self'; base-uri 'none'"
        return response
