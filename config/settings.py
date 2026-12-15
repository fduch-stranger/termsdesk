import os, json
from pathlib import Path
BASE_DIR = Path(__file__).resolve().parent.parent
local_path = BASE_DIR / "private/runtime.json"
local = json.loads(local_path.read_text()) if local_path.exists() else {}
def setting(name, default=None):
    return os.environ.get(name, local.get(name, default))
SECRET_KEY = setting("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    raise RuntimeError("DJANGO_SECRET_KEY must be configured; use the local setup command")
DEBUG = setting("DJANGO_DEBUG", "false").lower() == "true"
ALLOWED_HOSTS = setting("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver").split(",")
INSTALLED_APPS = ["django.contrib.auth", "django.contrib.contenttypes", "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles", "contract_app.apps.ContractAppConfig"]
MIDDLEWARE = ["django.middleware.security.SecurityMiddleware", "django.contrib.sessions.middleware.SessionMiddleware", "django.middleware.common.CommonMiddleware", "django.middleware.csrf.CsrfViewMiddleware", "django.contrib.auth.middleware.AuthenticationMiddleware", "contract_app.middleware.AccountBoundaryMiddleware", "django.contrib.messages.middleware.MessageMiddleware", "django.middleware.clickjacking.XFrameOptionsMiddleware"]
ROOT_URLCONF = "config.urls"
TEMPLATES = [{"BACKEND":"django.template.backends.django.DjangoTemplates", "DIRS":[], "APP_DIRS":True, "OPTIONS":{"context_processors":["django.template.context_processors.request", "django.contrib.auth.context_processors.auth", "django.contrib.messages.context_processors.messages", "contract_app.context.nav_roles"]}}]
WSGI_APPLICATION = "config.wsgi.application"
DATABASES = {"default":{"ENGINE":"django.db.backends.postgresql", "NAME":setting("DB_NAME","termsdesk"), "USER":setting("DB_USER","termsdesk"), "PASSWORD":setting("DB_PASSWORD"), "HOST":setting("DB_HOST","127.0.0.1"), "PORT":setting("DB_PORT","55459"), "CONN_MAX_AGE":0, "OPTIONS":{"connect_timeout":5}}}
DATABASES['default']['TEST'] = {'NAME': 'test_termsdesk_' + str(os.getpid())}
DATABASES['default']['OPTIONS']['sslmode'] = setting('DB_SSLMODE', 'prefer' if DEBUG else 'verify-full')
if setting('DB_SSLROOTCERT'):
    DATABASES['default']['OPTIONS']['sslrootcert'] = setting('DB_SSLROOTCERT')
if not DEBUG and DATABASES['default']['OPTIONS']['sslmode'] != 'verify-full':
    raise RuntimeError('Production PostgreSQL requires verify-full TLS.')
# Enable only behind an internal ingress which overwrites this header.
if setting('TRUST_HTTPS_PROXY', 'false').lower() == 'true':
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
SECURE_SSL_REDIRECT = setting('DJANGO_SSL_REDIRECT', 'false').lower() == 'true'
AUTH_PASSWORD_VALIDATORS = [{"NAME":"django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},{"NAME":"django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS":{"min_length":14}},{"NAME":"django.contrib.auth.password_validation.CommonPasswordValidator"},{"NAME":"django.contrib.auth.password_validation.NumericPasswordValidator"}]
LANGUAGE_CODE="en-gb"
TIME_ZONE="UTC"
USE_I18N=True
USE_TZ=True
STATIC_URL="/static/"
STATIC_ROOT=BASE_DIR/"private/static"
DEFAULT_AUTO_FIELD="django.db.models.BigAutoField"
LOGIN_URL="/login/"
LOGIN_REDIRECT_URL="/"
LOGOUT_REDIRECT_URL="/login/"
SESSION_COOKIE_HTTPONLY=True
SESSION_COOKIE_SAMESITE="Strict"
CSRF_COOKIE_SAMESITE="Strict"
SESSION_COOKIE_AGE=3600
SESSION_EXPIRE_AT_BROWSER_CLOSE=True
SESSION_COOKIE_SECURE=not DEBUG
CSRF_COOKIE_SECURE=not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF=True
X_FRAME_OPTIONS="SAMEORIGIN"
SECURE_REFERRER_POLICY="same-origin"
CONTRACT_IMPORT_ROOT=Path(setting("CONTRACT_IMPORT_ROOT", str(BASE_DIR/"samples")))
EVIDENCE_ROOT=Path(setting("EVIDENCE_ROOT", str(BASE_DIR/"private/evidence")))
EVIDENCE_MIN_FREE_BYTES=int(setting('EVIDENCE_MIN_FREE_BYTES', '209715200'))
DOCUMENT_ROOT=EVIDENCE_ROOT
BEDROCK_APPROVED=False
# Runtime integration approval is read by the integration service; a boolean alone never enables it.
LOGGING={"version":1,"disable_existing_loggers":False,"handlers":{"console":{"class":"logging.StreamHandler"}},"root":{"handlers":["console"],"level":"WARNING"}}

LOGGING["loggers"] = {"finance.trace": {"handlers": ["console"], "level": "INFO", "propagate": False}}

IMPORT_ROOTS={"pilot": str(CONTRACT_IMPORT_ROOT)}

# Approved integration contracts are mounted externally and never committed with real mappings.
# Missing configuration leaves connectors disabled; API users cannot enable a connector.
INTEGRATION_CONFIG_PATH = setting('INTEGRATION_CONFIG_PATH')
if INTEGRATION_CONFIG_PATH:
    integration_config = json.loads(Path(INTEGRATION_CONFIG_PATH).read_text())
    permitted = {'APPROVED_BEDROCK'}
    if not isinstance(integration_config, dict) or set(integration_config) - permitted:
        raise RuntimeError('Unsupported integration configuration fields.')
    APPROVED_BEDROCK = integration_config.get('APPROVED_BEDROCK', {})

# Process-start controls; no request is allowed to select an admission profile.
PDF_IMPORT_POLICY = setting('PDF_IMPORT_POLICY', 'legacy-pdf-v1')
# Outside DEBUG, only an explicitly selected Bedrock provider can propose terms.
DEMO_AI_EXTRACTION = setting('DEMO_AI_EXTRACTION', 'off')
# Enable to restrict extraction to sources carrying the course fixture banner.
AI_SYNTHETIC_ONLY = str(setting('AI_SYNTHETIC_ONLY', 'false')).lower() in ('1', 'true', 'yes')
if PDF_IMPORT_POLICY not in {'legacy-pdf-v1', 'pdf-static-signature-v1', 'pdf-isolated-pages-v1'}:
    raise RuntimeError('Invalid PDF_IMPORT_POLICY')
def strict_runtime_bool(name, default='true'):
    value = setting(name, default)
    if value not in ('true', 'false'):
        raise RuntimeError(f'{name} must be true or false')
    return value == 'true'
PDF_PREVIEW_ENABLED = strict_runtime_bool('PDF_PREVIEW_ENABLED')
PDF_ORIGINAL_DOWNLOAD_ENABLED = strict_runtime_bool('PDF_ORIGINAL_DOWNLOAD_ENABLED')

PDF_ISOLATED_PREVIEW_ENABLED = strict_runtime_bool('PDF_ISOLATED_PREVIEW_ENABLED')
PDF_RENDER_IMAGE = setting('PDF_RENDER_IMAGE', '')
if PDF_RENDER_IMAGE and not __import__('re').fullmatch(r'sha256:[0-9a-f]{64}', PDF_RENDER_IMAGE):
    raise RuntimeError('PDF_RENDER_IMAGE must be an exact local sha256 image ID')

FINANCE_WORKSPACE = setting("FINANCE_WORKSPACE", "DEMO")
FINANCE_REGION = setting("AWS_REGION", "eu-central-1")
FINANCE_CHAT_MODEL = setting("FINANCE_CHAT_MODEL", "eu.amazon.nova-lite-v1:0")
FINANCE_FACT_MODEL = setting("FINANCE_FACT_MODEL", "eu.amazon.nova-pro-v1:0")
FINANCE_PLACEMENT_MODEL = setting("FINANCE_PLACEMENT_MODEL", "eu.amazon.nova-2-lite-v1:0")
PURCHASE_READER_MODEL = setting("PURCHASE_READER_MODEL", "eu.amazon.nova-2-lite-v1:0")
FINANCE_EMBED_MODEL = setting("FINANCE_EMBED_MODEL", "amazon.titan-embed-text-v2:0")
FINANCE_RERANK_MODEL = setting("FINANCE_RERANK_MODEL", "amazon.rerank-v1:0")
FINANCE_RERANK = str(setting("FINANCE_RERANK", "true")).lower() == "true"
