import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

DEBUG = False

SLUG_ASSOC = 'def'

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
    }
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

# Self-hosted installation (optional): an installation hosting LarpManager for its own organizations.
# The main domain lists its organizations instead of the LarpManager presentation pages, mails are
# sent from the installation account and the privacy policy names the installation as controller.
# SELF_HOSTED = True
# SELF_HOSTED_TITLE = 'Events of Example Association'
# SELF_HOSTED_IMPRINT_URL = 'https://www.example.org/imprint/'
# Logo next to the title in the navigation bar (dark background) and favicon of the main site:
# a static file path, or a URL
# SELF_HOSTED_LOGO = 'example/logo-dark-background.png'
# SELF_HOSTED_FAVICON = 'example/favicon.png'
# Sender of the mails of organizations without their own mail server, and of the installation mails
# SELF_HOSTED_MAIL_SENDER = 'events@example.org'
# SELF_HOSTED_MAIL_SENDER_NAME = 'Events - Example Association'
# Domain of the generated addresses of delegated accounts (they have no mailbox: mails go to the main account)
# SELF_HOSTED_DELEGATED_EMAIL_DOMAIN = 'example.org'
# Privacy policy: either redirect to the policy of your website...
# SELF_HOSTED_PRIVACY_URL = 'https://www.example.org/privacy/'
# ...or let the installation show its own, filled with these data
# SELF_HOSTED_PRIVACY_CONTROLLER = 'Example Association\nExample Street 1\n12345 Example City'
# SELF_HOSTED_PRIVACY_EMAIL = 'privacy@example.org'
# SELF_HOSTED_PRIVACY_AUTHORITY_NAME = 'Data protection authority of your country'
# SELF_HOSTED_PRIVACY_AUTHORITY_URL = 'https://www.example-authority.org/'
# SELF_HOSTED_PRIVACY_PROCESSORS = [
#     'Example Hosting Ltd., Example City (hosting)',
#     'Example Mail Ltd., Example City (sending of mails)',
# ]
# SELF_HOSTED_PRIVACY_UPDATED = '2026-01-01'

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
