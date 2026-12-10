import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

DEBUG = False

# Installation mode, see docs/10-self-hosting.md. Set only one of them:
# - SINGLE_ORGANIZATION: single-organization installation, every request loads the organization with
#   this slug (older installations set it as SLUG_ASSOC, still read as fallback);
# - MULTI_ORGANIZATION = True (below): multi-organization installation, remove SINGLE_ORGANIZATION.
SINGLE_ORGANIZATION = 'def'

PAYPAL_TEST = False

SECRET_KEY = os.environ.get('SECRET_KEY')

ADMINS = [
  (os.environ.get('ADMIN_NAME'), os.environ.get('ADMIN_EMAIL')),
]

CONN_MAX_AGE = 60

DATABASES = {
    'default': {
        'ENGINE': 'dj_db_conn_pool.backends.postgresql',
        'NAME': os.environ.get('DB_NAME'),
        'USER': os.environ.get('DB_USER'),
        'PASSWORD': os.environ.get('DB_PASS'),
        'HOST': os.environ.get('DB_HOST'),
        'PORT': '5432',
   }
}

# Static & Media

MEDIA_URL = "/media/"
MEDIA_ROOT = os.path.join(BASE_DIR, "../media")

# Copies of replaced uploads: keep outside MEDIA_ROOT so they are never served
MEDIA_BKP_ROOT = os.path.join(BASE_DIR, "../media_bkp")

STATIC_URL = "/static/"
STATIC_ROOT = os.path.join(BASE_DIR, "../static")

COMPRESS_ROOT = STATIC_ROOT
COMPRESS_URL = STATIC_URL

# Social Account

SOCIALACCOUNT_ADAPTER = 'larpmanager.utils.auth.adapter.MySocialAccountAdapter'
ACCOUNT_ADAPTER = 'larpmanager.utils.auth.adapter.MyAccountAdapter'

AUTHENTICATION_BACKENDS = [
    # axes must be first to intercept locked accounts before auth
    'axes.backends.AxesStandaloneBackend',

    # Needed to login by username in Django admin, regardless of `allauth`
    'larpmanager.utils.auth.backend.EmailOrUsernameModelBackend',

    # `allauth` specific authentication methods, such as login by e-mail
    'allauth.account.auth_backends.AuthenticationBackend',
]

SITE_ID = 1

# Provider specific settings
SOCIALACCOUNT_PROVIDERS = {
    'google': {
        'APP': {
            'client_id': os.environ.get('GOOGLE_CLIENTID', ''),
            'secret': os.environ.get('GOOGLE_SECRET', '')
        }, 'SCOPE': [
            'profile',
            'email',
        ], 'AUTH_PARAMS': {
            'access_type': 'online',
        },
    },
}

_easyverein_client_id = os.environ.get('EASYVEREIN_OIDC_CLIENT_ID')
_easyverein_secret = os.environ.get('EASYVEREIN_OIDC_SECRET')

if bool(_easyverein_client_id) != bool(_easyverein_secret):
    raise ImproperlyConfigured(
        'Set both EASYVEREIN_OIDC_CLIENT_ID and EASYVEREIN_OIDC_SECRET to enable EasyVerein login.'
    )

if _easyverein_client_id and _easyverein_secret:
    SOCIALACCOUNT_PROVIDERS['openid_connect'] = {
        'APPS': [
            {
                'provider_id': 'easyverein',
                'name': 'EasyVerein',
                'client_id': _easyverein_client_id,
                'secret': _easyverein_secret,
                'settings': {
                    'server_url': 'https://easyverein.com/oauth2/.well-known/openid-configuration',
                    # myself and custom carry member id, groups and profile data used by the easyverein feature
                    'scope': ['openid', 'profile', 'myself', 'custom'],
                },
            },
        ],
    }

# CACHE - select2

CACHES = {
    'default': {
        'BACKEND': 'django_redis.cache.RedisCache',
        'LOCATION': 'redis://redis:6379/1',
        'OPTIONS': {
            "COMPRESSOR": "django_redis.compressors.zlib.ZlibCompressor",
            'SOCKET_TIMEOUT': 5,
        },
        "TIMEOUT": 3600 * 24 * 15,

    },
    'select2': {
        'BACKEND': 'django_redis.cache.RedisCache',
        'LOCATION': 'redis://redis:6379/2',
        'OPTIONS': {
            "COMPRESSOR": "django_redis.compressors.zlib.ZlibCompressor",
            'SOCKET_TIMEOUT': 5,
        },
    },
}

SESSION_COOKIE_AGE = 3600 * 24 * 7

SESSION_SAVE_EVERY_REQUEST = False

SELECT2_CACHE_BACKEND = 'select2'

SESSION_ENGINE = "django.contrib.sessions.backends.cache"

# Optmistic imagekit to reduce cache load
IMAGEKIT_DEFAULT_CACHEFILE_STRATEGY = 'imagekit.cachefiles.strategies.Optimistic'


# Configurazione del logging
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '[{asctime}] {levelname} {module} {message}',
            'style': '{',
        },
        'simple': {
            'format': '{levelname} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'file': {
            'level': 'ERROR',
            'class': 'logging.FileHandler',
            'filename': 'error.log',
            'formatter': 'verbose',
        },
        'mail_admins': {
            'level': 'ERROR',
            'class': 'django.utils.log.AdminEmailHandler',
            'formatter': 'verbose',
        },
    },
    'loggers': {
        'django': {
            'handlers': ['file', 'mail_admins'],
            'level': 'ERROR',
            'propagate': True,
        },
    },
}

USE_X_FORWARDED_HOST = True
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
CSRF_TRUSTED_ORIGINS = ['http://localhost:8264', 'http://127.0.0.1:8264']

# real client IP, set by nginx (also used by axes and logs via get_client_ip)
RATELIMIT_IP_META_KEY = 'HTTP_X_REAL_IP'

# captcha
RECAPTCHA_PUBLIC_KEY = os.environ.get('RECAPTCHA_PUBLIC', '')
RECAPTCHA_PRIVATE_KEY = os.environ.get('RECAPTCHA_PRIVATE', '')

# Amazon SES Configuration (optional - email sending fallback)
AWS_SES_ACCESS_KEY_ID = os.environ.get('AWS_SES_ACCESS_KEY_ID')
AWS_SES_SECRET_ACCESS_KEY = os.environ.get('AWS_SES_SECRET_ACCESS_KEY')
AWS_SES_REGION_NAME = os.environ.get('AWS_SES_REGION_NAME', 'us-east-1')
AWS_SES_CONFIGURATION_SET = os.environ.get('AWS_SES_CONFIGURATION_SET')
AWS_SNS_TOPIC_ARN = os.environ.get('AWS_SNS_TOPIC_ARN')

# LARP Radar partner API (optional - publication is disabled if the key is unset)
LARP_RADAR_API_KEY = os.environ.get('LARP_RADAR_API_KEY')
LARP_RADAR_ORIGIN = os.environ.get('LARP_RADAR_ORIGIN', 'https://larpmanager.com')

# Mails (optional, any installation mode): sender of the mails of organizations without their own
# mail server, and of the installation mails; replies go to the main mail of the organization.
# If unset, mails are sent from info@larpmanager.com and <slug>@larpmanager.com.
# MAIL_DEFAULT_SENDER = 'events@example.org'
# MAIL_DEFAULT_SENDER_NAME = 'Events - Example Association'

# Domain of the generated addresses of delegated accounts (any installation mode). They have no
# mailbox, mails go to the main account: use a domain without real mailboxes. Default: larpmanager.com
# DELEGATED_EMAIL_DOMAIN = 'delegated.example.org'

# Multi-organization installation (optional, cannot be set together with SINGLE_ORGANIZATION): an installation
# hosting LarpManager for its own organizations. The main domain lists its organizations instead of the
# LarpManager presentation pages, and the privacy policy names the installation as controller.
# MULTI_ORGANIZATION = True
# MAIN_SITE_TITLE = 'Events of Example Association'
# MAIN_SITE_IMPRINT_URL = 'https://www.example.org/imprint/'
# Logo next to the title in the navigation bar (dark background) and favicon of the main site:
# a static file path, or a URL
# MAIN_SITE_LOGO = 'example/logo-dark-background.png'
# MAIN_SITE_FAVICON = 'example/favicon.png'
# Privacy policy, main switch MAIN_SITE_GDPR: without it no privacy link is shown and /privacy/ is not found
# MAIN_SITE_GDPR = True
# either redirect to the policy of your website...
# MAIN_SITE_PRIVACY_URL = 'https://www.example.org/privacy/'
# ...or let the installation show its own, filled with these data (controller and email required)
# MAIN_SITE_PRIVACY_CONTROLLER = 'Example Association\nExample Street 1\n12345 Example City'
# MAIN_SITE_PRIVACY_EMAIL = 'privacy@example.org'
# Where the servers are, completing "servers located in ..." (omitted if unset)
# MAIN_SITE_PRIVACY_SERVERS_LOCATION = 'Germany (European Union)'
# MAIN_SITE_PRIVACY_AUTHORITY_NAME = 'Data protection authority of your country'
# MAIN_SITE_PRIVACY_AUTHORITY_URL = 'https://www.example-authority.org/'
# MAIN_SITE_PRIVACY_PROCESSORS = [
#     'Example Hosting Ltd., Example City (hosting)',
#     'Example Mail Ltd., Example City (sending of mails)',
# ]
# MAIN_SITE_PRIVACY_UPDATED = '2026-01-01'

# Uploaded media on S3 (optional, for the whole installation). With LM_S3_BUCKET set, uploads are stored in
# the bucket below the slug of their organization ("_shared/" for files of no organization, e.g. profiles).
# The bucket stays private: /media/<name> redirects to a presigned URL, so the web server must pass /media/
# to Django for files not found locally (generated PDFs, QR codes and other caches stay in MEDIA_ROOT),
# keeping the security headers of the /media/ location: see docs/10-self-hosting.md.
# Stylesheets and fonts are streamed by Django instead (the CSP allows them only from 'self'), and the
# organization/event skin CSS always stays in MEDIA_ROOT.
# Credentials come from the default AWS chain (e.g. ECS task role) and need s3:GetObject, s3:PutObject,
# s3:DeleteObject on arn:aws:s3:::<bucket>/* and s3:ListBucket on arn:aws:s3:::<bucket>.
# Existing local files are copied with: python manage.py media_to_s3 [--dry-run]
# LM_S3_BUCKET = os.environ.get('LM_S3_BUCKET', '')
# LM_S3_REGION = os.environ.get('LM_S3_REGION', 'eu-central-1')
# LM_S3_URL_EXPIRE = 3600

_docker = os.environ.get('DOCKER') == 'true'

SECURE_SSL_REDIRECT = not _docker
SECURE_HSTS_SECONDS = 0 if _docker else 31536000
SESSION_COOKIE_SECURE = not _docker
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SECURE = not _docker
CSRF_COOKIE_HTTPONLY = False  # Must stay False, as JS reads token for AJAX X-CSRFToken header
CSRF_COOKIE_SAMESITE = 'Lax'  # Strict would break Google OAuth redirect
SECURE_BROWSER_XSS_FILTER = True
