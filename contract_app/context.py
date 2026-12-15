"""Template context: the signed-in user's pilot roles, computed once per request (navigation only).

Navigation visibility is cosmetic; every view keeps its own server-side role check.
"""
from . import access


def nav_roles(request):
    roles = getattr(request, '_nav_roles', None)
    if roles is None:
        user = getattr(request, 'user', None)
        roles = {role: access.has_role(user, role) for role in ('reviewer', 'reader', 'administrator')}
        roles['content'] = roles['reviewer'] or roles['reader']
        request._nav_roles = roles
    return {'nav_roles': roles}
