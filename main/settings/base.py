"""
Django settings for main project.
"""

import os
import re
from pathlib import Path

from django.utils.csp import CSP

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

# SECURITY WARNING: keep the secret key used in production secret!
# No default: only the development and test settings fall back to a fixed key (see __init__.py, test.py)
SECRET_KEY = os.environ.get('SECRET_KEY')

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = True

# ALLOWED_HOSTS = ['.larpmanager.com']
ALLOWED_HOSTS = ['127.0.0.1', 'localhost', '0.0.0.0']

# Application definition
INSTALLED_APPS = [
    'larpmanager.apps.LarpManagerConfig',
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.sitemaps',
    'django.contrib.humanize',
    # 'django.contrib.sites',
    'phonenumber_field',
    'tinymce',
    'django_select2',
    'paypal.standard.ipn',
    'imagekit',
    'corsheaders',
    'background_task',
    'safedelete',
    'colorfield',
    'allauth',
    'allauth.account',
    'allauth.socialaccount',
    'allauth.socialaccount.providers.google',
    'allauth.socialaccount.providers.openid_connect',
    'import_export',
    'compressor',
    'debug_toolbar',
    'django_recaptcha',
    'axes',
    'django_otp',
    'django_otp.plugins.otp_totp',
    'django_otp.plugins.otp_static',
]

OTP_TOTP_ISSUER = 'LarpManager'

MIDDLEWARE = [
    # Profiling middleware first to track everything
    'larpmanager.middleware.profiler.ProfilerMiddleware',
    # CORS to set headers early
    'corsheaders.middleware.CorsMiddleware',
    # Security middleware
    'django.middleware.security.SecurityMiddleware',
    # Content-Security-Policy headers
    'django.middleware.csp.ContentSecurityPolicyMiddleware',
    # Session middleware needed by auth
    'django.contrib.sessions.middleware.SessionMiddleware',
    # Axes: rate limiting on login
    'axes.middleware.AxesMiddleware',
    # URL correction before other processing
    'larpmanager.middleware.url.CorrectUrlMiddleware',
    # Messages depends on sessions
    'django.contrib.messages.middleware.MessageMiddleware',
    # Remembers the subdomain a social login started from - needs the session
    'larpmanager.middleware.sso.SocialLoginTargetMiddleware',
    # Token auth (login using social provider) - before standard auth
    'larpmanager.middleware.token.TokenAuthMiddleware',
    # Authentication (must be before anything that depends on request.user)
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    # OTP: marks request.user as verified if they passed 2FA
    'django_otp.middleware.OTPMiddleware',
    # Blocks sessions of users with an OTP device that did not pass 2FA, whatever the login method
    'larpmanager.middleware.second_factor.SecondFactorMiddleware',
    # Custom middleware for exception handling and locale
    'larpmanager.middleware.exception.ExceptionHandlingMiddleware',
    'larpmanager.middleware.broken.BrokenLinkEmailsMiddleware',
    'larpmanager.middleware.locale.LocaleAdvMiddleware',
    'larpmanager.middleware.association.AssociationIdentifyMiddleware',
    # Refuses data sent from a page opened with another account
    'larpmanager.middleware.page_member.PageMemberMiddleware',
    'larpmanager.middleware.translation.AssociationTranslationMiddleware',
    # Debug toolbar
    'debug_toolbar.middleware.DebugToolbarMiddleware',
    # Common middleware handles APPEND_SLASH - must be near the end
    'django.middleware.common.CommonMiddleware',
    # CSRF protection
    'django.middleware.csrf.CsrfViewMiddleware',
    # Clickjacking protection
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    # Account middleware last
    'allauth.account.middleware.AccountMiddleware',
]

ROOT_URLCONF = 'main.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [str(BASE_DIR.joinpath('templates'))],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'django.template.context_processors.csp',
                'larpmanager.utils.core.context_processors.cache_association',
            ],
        },
    },
]

WSGI_APPLICATION = 'main.wsgi.application'

# Database

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }
}

# Password validation

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# Internationalization

LANGUAGE_CODE = 'en'

LANGUAGES = [
    ('en', 'English'),
    ('it', 'Italiano'),
    ('es', 'Espa\u00f1ol'),
    ('de', 'Deutsch'),
    ('fr', 'Fran\u00e7ais'),
    ('cs', '\u010ce\u0161tina'),
    ('pl', 'Polski'),
    ('nl', 'Nederlands'),
    ('nb', 'Norsk'),
    ('sv', 'Svenska'),
    ('fi', 'suomi'),
    ('pt', 'Portugu\u00eas'),
    ('el', '\u0395\u03bb\u03bb\u03b7\u03bd\u03b9\u03ba\u03ac'),
    ('da', 'Dansk'),
    # ('et', 'Eesti'),
    # ('uk', '\u0443\u043a\u0440\u0430\u0457\u043d\u0441\u044c\u043a\u0430 \u043c\u043e\u0432\u0430'),
    # ('bg', '\u0431\u044a\u043b\u0433\u0430\u0440\u0441\u043a\u0438 \u0435\u0437\u0438\u043a'),
    # ('hu', 'magyar nyelv'),
    # ('lt', 'lietuvi\u0173 kalba'),
    # ('ru', '\u0440\u0443\u0441\u0441\u043a\u0438\u0439 \u044f\u0437\u044b\u043a'),
    # ('lv', 'latvie\u0161u valoda'),
    # ('ro', 'Daco-Romanian'),
    # ('sk', 'sloven\u010dina'),
    # ('sl', 'sloven\u0161\u010dina'),
    # ('tr', 'T\u00fcrk\u00e7e'),
    # ('id', 'Bahasa Indonesia'),
    # ('ja', '\u65e5\u672c\u8a9e'),
    # ('ko', '\ud55c\uad6d\uc5b4'),
    # ('zh', '\u6c49\u8bed'),
]

LOCALE_PATHS = [
    BASE_DIR / 'locale',
]

TIME_ZONE = 'UTC'

USE_I18N = True

USE_L10N = True

USE_TZ = True

DEFAULT_AUTO_FIELD = 'django.db.models.AutoField'

# Static files (CSS, JavaScript, Images)

STATIC_URL = '/static/'

STATIC_ROOT = os.path.join(BASE_DIR, '../../static-prod')

MEDIA_URL = '/media/'

MEDIA_ROOT = os.path.join(BASE_DIR, '../../media')

# Uploaded media on S3 (optional, for the whole installation): set the bucket name, e.g. with the
# environment variable LM_S3_BUCKET. Credentials come from the default AWS chain (instance or task role,
# environment variables). Files are stored below the slug of their organization and served through
# /media/, which redirects to a presigned URL valid for LM_S3_URL_EXPIRE seconds.
LM_S3_BUCKET = os.environ.get('LM_S3_BUCKET', '')
LM_S3_REGION = os.environ.get('LM_S3_REGION', 'eu-central-1')
LM_S3_URL_EXPIRE = int(os.environ.get('LM_S3_URL_EXPIRE', '3600'))

STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'larpmanager.utils.io.static_storage.HashedStaticFilesStorage'},
}


# Tinymce
TINYMCE_JS_URL = 'node_modules/tinymce/tinymce.min.js'
TINYMCE_DEFAULT_CONFIG = {
    'width': '100%',
    'height': '15em',
    'plugins': 'lists advlist autosave fullscreen table image link code autoresize wordcount autolink accordion emoticons media searchreplace codesample anchor',
    'toolbar': 'undo redo | styles | bold italic fontsizeselect forecolor backcolor hr | alignleft aligncenter alignright alignjustify | outdent indent | numlist bullist | restoredraft searchreplace | fullscreen code wordcount | image media emoticons accordion codesample anchor',
    'menubar': 'file edit insert view format table link image tools help',
    'convert_urls': False,
    'content_style': 'p {margin: 0.2em} .marker { color: #006ce7 !important; font-weight: bold; } .spoiler { background-color: #000; color: #000; }',
    'style_formats': [{'title': 'Spoiler', 'inline': 'span', 'classes': 'spoiler'}],
    'style_formats_merge': True,
    'contextmenu': False,
    'license_key': 'gpl',
    'promotion': False,

    'automatic_uploads': True,
    'file_picker_types': 'image media',
    'paste_data_images': False,

    # Preserve Font Awesome <i> tags (empty elements with class attributes)
    'extended_valid_elements': 'i[class|style|aria-hidden|title]',

    # "skin_url": "/static/larpmanager/assets/tinymce/lm_skin",
}


TINYMCE_COMPRESSOR = False
# Loaded before init_tinymce.js, which resolves named callbacks from window
TINYMCE_EXTRA_MEDIA = {'js': ['larpmanager/assets/js/tinymce-upload.js']}

SECURE_REFERRER_POLICY = 'origin'

# Prevent browser MIME-sniffing of served content (esp. user uploads in /media/)
SECURE_CONTENT_TYPE_NOSNIFF = True

# Content-Security-Policy (Django built-in). Inline scripts/styles are still used
# throughout the templates, so 'unsafe-inline' stays for now; the policy still
# restricts script/style loading to self plus the known CDNs and blocks
# object/base injection as defense-in-depth against stored XSS.
_CSP_CDN_HOSTS = [
    'https://cdnjs.cloudflare.com',
    'https://cdn.jsdelivr.net',
    'https://cdn.datatables.net',
    'https://code.jquery.com',
    'https://unpkg.com',
    'https://cdn.canvasjs.com',
    'https://static.cloudflareinsights.com/'
]

SECURE_CSP = {
    'default-src': [CSP.SELF],
    'script-src': [
        CSP.SELF,
        CSP.UNSAFE_INLINE,
        CSP.UNSAFE_EVAL,
        *_CSP_CDN_HOSTS,
        'https://*.paypal.com',
        'https://gateway.sumup.com',
        'https://www.googletagmanager.com',
        'https://www.google.com',
        'https://www.gstatic.com',
        'https://static.hotjar.com',
        'https://script.hotjar.com',
        'https://*.hotjar.com',
    ],
    'style-src': [
        CSP.SELF,
        CSP.UNSAFE_INLINE,
        *_CSP_CDN_HOSTS,
        'https://*.hotjar.com',
        'https://fonts.googleapis.com',
        # Stylesheet injected by the browser built-in page translation
        'https://www.gstatic.com',
    ],
    'font-src': [
        CSP.SELF,
        'data:',
        *_CSP_CDN_HOSTS,
        'https://*.hotjar.com',
        'https://fonts.gstatic.com',
    ],
    'img-src': [CSP.SELF, 'data:', 'blob:', 'https:'],
    'media-src': [CSP.SELF, 'data:', 'blob:', 'https:'],
    'connect-src': [
        CSP.SELF,
        'https://*.paypal.com',
        'https://gateway.sumup.com',
        'https://api.thecatapi.com',
        'https://*.hotjar.com',
        'https://*.hotjar.io',
        # Hotjar streams recordings over WebSocket; wss: is not covered by the https: sources
        'wss://*.hotjar.com',
        # Google Analytics / Tag Manager / Ads beacons
        'https://www.google-analytics.com',
        'https://*.google-analytics.com',
        'https://*.analytics.google.com',
        'https://www.googletagmanager.com',
        'https://*.googletagmanager.com',
        'https://www.google.com',
        'https://www.googleadservices.com',
        'https://ad.doubleclick.net',
        'https://*.g.doubleclick.net',
        # Address lookup in the leaflet map picker
        'https://nominatim.openstreetmap.org',
    ],
    # Hotjar (and other libs) spawn workers from blob: URLs; without this it
    # falls back to default-src 'self' and the worker is blocked
    'worker-src': [CSP.SELF, 'blob:'],
    'frame-src': [
        CSP.SELF,
        'https://*.paypal.com',
        'https://gateway.sumup.com',
        'https://www.youtube.com',
        'https://www.youtube-nocookie.com',
        'https://www.google.com',
        'https://www.googletagmanager.com',
        'https://larpmanager.com',
        'https://*.larpmanager.com',
    ],
    'object-src': [CSP.NONE],
    'base-uri': [CSP.SELF],
    'frame-ancestors': [CSP.SELF, 'https://larpmanager.com', 'https://*.larpmanager.com'],
}

# Stricter policy only reported, never enforced: inline scripts need the request nonce
# and eval is forbidden. Violations are collected by /csp-report/ and mailed weekly.
SECURE_CSP_REPORT_ONLY = {
    **SECURE_CSP,
    'script-src': [
        CSP.NONCE if source == CSP.UNSAFE_INLINE else source
        for source in SECURE_CSP['script-src']
        if source != CSP.UNSAFE_EVAL
    ] + [CSP.REPORT_SAMPLE],
    'report-uri': ['/csp-report/'],
}

# Session and CSRF cookie security
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = False

# Accounting

MAX_ROUNDING_TOLERANCE = 0.05

# Demo user password (used for creating demo accounts)
DEMO_PASSWORD = 'pippo'

# Maximum file upload size (10MB for TinyMCE uploads)
MAX_UPLOAD_SIZE = 10 * 1024 * 1024  # 10MB in bytes

# Allowed file extensions for TinyMCE uploads
# SECURITY: SVG files are excluded due to XSS risk (can contain JavaScript)
ALLOWED_UPLOAD_EXTENSIONS = {
    # Images
    '.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp',
    # Documents
    '.pdf', '.doc', '.docx', '.odt', '.txt',
    # Audio/Video
    '.mp3', '.mp4', '.webm', '.ogg', '.wav',
}

# Upload rate limiting settings
UPLOAD_RATE_LIMIT = 10  # Maximum uploads per time window
UPLOAD_RATE_WINDOW = 60  # Time window in seconds (1 minute)
UPLOAD_MAX_STORAGE_PER_USER = 100 * 1024 * 1024  # 100MB total per user

# MIME type validation for uploads
# SECURITY: image/svg+xml is excluded due to XSS risk (SVGs can contain JavaScript)
ALLOWED_MIME_TYPES = {
    # Images
    'image/jpeg', 'image/png', 'image/gif', 'image/webp', 'image/bmp',
    # Documents
    'application/pdf', 'application/msword', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'application/vnd.oasis.opendocument.text', 'text/plain',
    # Audio/Video
    'audio/mpeg', 'video/mp4', 'video/webm', 'audio/ogg', 'video/ogg', 'audio/wav', 'audio/wave',
}


# email

MAILERS = {
    'default': {
        'BACKEND': 'django.core.mail.backends.console.EmailBackend',
    },
}

MAIL_BATCH_SIZE = 10

MAIL_BATCH_INTERVAL = 1

MAIL_MAX_RECIPIENTS = 2000

# Amazon SES Configuration (optional - fallback when custom SMTP not configured)
AWS_SES_ACCESS_KEY_ID = None
AWS_SES_SECRET_ACCESS_KEY = None
AWS_SES_REGION_NAME = 'us-east-1'

# SES configuration set publishing bounce/complaint events to SNS (optional)
AWS_SES_CONFIGURATION_SET = None

# SNS topic allowed to post to the SES notification endpoint
AWS_SNS_TOPIC_ARN = None

# Anthropic API key for the live chat assistant (optional - chat is disabled if unset)
ANTHROPIC_API_KEY = None

# LARP Radar partner API (optional - publication is disabled if the key is unset)
LARP_RADAR_API_KEY = None
LARP_RADAR_ORIGIN = 'https://larpmanager.com'

# Development only: without an API key, use the credentials of a local "ant auth login"
ANTHROPIC_USE_LOCAL_LOGIN = False

# Optional CLI agent used for translation instead of DeepL.
LLM_TRANSLATION_AGENT = None
LLM_TRANSLATION_MODEL = None
LLM_TRANSLATION_MAX_TOKENS = 4000

X_FRAME_OPTIONS = 'SAMEORIGIN'

DBBACKUP_STORAGE = 'django.core.files.storage.FileSystemStorage'
BACKUP_ROOT = os.path.join(BASE_DIR, '../../../backup')
DBBACKUP_STORAGE_OPTIONS = {'location': BACKUP_ROOT}

SECURE_CROSS_ORIGIN_OPENER_POLICY = 'same-origin-allow-popups'

# safe delete
SAFE_DELETE_FIELD_NAME = 'deleted'

CLEAN_DB = [
    "delete from larpmanager_textversion where created < CURRENT_DATE - INTERVAL '6 months';",
    "delete from larpmanager_log where created < CURRENT_DATE - INTERVAL '6 months';",
    # "delete from paypal_ipn where created < CURRENT_DATE - INTERVAL '6 months';",
    "delete from background_task where run_at < CURRENT_DATE - INTERVAL '7 day';",
    "delete from background_task_completedtask where run_at < CURRENT_DATE - INTERVAL '7 day';",
    "delete from larpmanager_paymentinvoice where deleted < CURRENT_DATE - INTERVAL '7 day';",
    "delete from larpmanager_shuttleservice where deleted < CURRENT_DATE - INTERVAL '7 day';",

    "delete from larpmanager_registrationchoice where deleted < CURRENT_DATE - INTERVAL '6 months';",
    "delete from larpmanager_registrationanswer where deleted < CURRENT_DATE - INTERVAL '6 months';",
    "delete from larpmanager_writingchoice where deleted < CURRENT_DATE - INTERVAL '6 months';",
    "delete from larpmanager_writinganswer where deleted < CURRENT_DATE - INTERVAL '6 months';",
    "delete from larpmanager_accountingitempayment where deleted < CURRENT_DATE - INTERVAL '6 months';",
    "delete from larpmanager_accountingitemtransaction where deleted < CURRENT_DATE - INTERVAL '6 months';",
    "delete from larpmanager_accountingitemdiscount where deleted < CURRENT_DATE - INTERVAL '6 months';",
    "delete from larpmanager_registrationcharacterrel where deleted < CURRENT_DATE - INTERVAL '6 months';",

    "delete from larpmanager_registrationchoice where registration_id in ( select id from larpmanager_registration where deleted < CURRENT_DATE - INTERVAL '6 months');",
    "delete from larpmanager_registrationanswer where registration_id in ( select id from larpmanager_registration where deleted < CURRENT_DATE - INTERVAL '6 months');",
    "delete from larpmanager_accountingitempayment where registration_id in ( select id from larpmanager_registration where deleted < CURRENT_DATE - INTERVAL '6 months');",
    "delete from larpmanager_accountingitemtransaction where registration_id in ( select id from larpmanager_registration where deleted < CURRENT_DATE - INTERVAL '6 months');",
    "delete from larpmanager_playerrelationship where registration_id in ( select id from larpmanager_registration where deleted < CURRENT_DATE - INTERVAL '6 months');",
    "delete from larpmanager_registrationcharacterrel where registration_id in ( select id from larpmanager_registration where deleted < CURRENT_DATE - INTERVAL '6 months');",
    "delete from larpmanager_registration where deleted < CURRENT_DATE - INTERVAL '6 months';",

    "delete from larpmanager_casting where deleted < CURRENT_DATE - INTERVAL '6 months';",
    "delete from larpmanager_relationship where deleted < CURRENT_DATE - INTERVAL '6 months';",
    "delete from larpmanager_larpmanagerprofiler where created < CURRENT_DATE - INTERVAL '6 months';",

    # recipients first: the foreign key is not cascading at database level
    "delete from larpmanager_emailrecipient where email_content_id in ( select id from larpmanager_emailcontent where created < CURRENT_DATE - INTERVAL '12 months');",
    "delete from larpmanager_emailcontent where created < CURRENT_DATE - INTERVAL '12 months';",
    "delete from axes_accesslog where attempt_time < CURRENT_DATE - INTERVAL '3 months';",

    # last, to reclaim the space freed by the deletions above
    'VACUUM (ANALYZE)',
]


DATETIME_INPUT_FORMATS = ['%Y-%m-%d %H:%M']

DATE_INPUT_FORMATS = ['%Y-%m-%d']

SELECT2_JS = ['node_modules/select2/dist/js/select2.full.min.js']
SELECT2_CSS = ['node_modules/select2/dist/css/select2.min.css']
SELECT2_I18N_PATH = 'node_modules/select2/dist/js/i18n'
SELECT2_I18N_AVAILABLE_LANGUAGES = ['en']

# paypal

# Sandbox PayPal environment, set to False in production
PAYPAL_TEST = True

PAYPAL_BUY_BUTTON_IMAGE = 'https://www.paypalobjects.com/digitalassets/c/website/marketing/apac/C2/logos-buttons/44_Yellow_CheckOut_Pill_Button.png'

# compressor

COMPRESS_OFFLINE = True

STATICFILES_FINDERS = (
    'django.contrib.staticfiles.finders.FileSystemFinder',
    'django.contrib.staticfiles.finders.AppDirectoriesFinder',
    # other finders..
    'compressor.finders.CompressorFinder',
)

# debug toolbar

DEBUG_TOOLBAR_CONFIG = {
    'SHOW_TOOLBAR_CALLBACK': 'larpmanager.middleware.base.show_toolbar',
}

LOCALE_PATHS = ('larpmanager/locale',)

# ACCOUNT_ACTIVATION_DAYS = 7
LOGIN_URL = '/login'
LOGIN_REDIRECT_URL = 'home'
LOGOUT_REDIRECT_URL = 'home'

# django-allauth settings
# Enable email-based user matching for social accounts
# This allows django-allauth to find users by email instead of username
# when users have username different from email
SOCIALACCOUNT_EMAIL_AUTHENTICATION = True
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = True
SOCIALACCOUNT_FORMS = {'signup': 'larpmanager.forms.social.SocialSignupForm'}
ACCOUNT_UNIQUE_EMAIL = True

ACCOUNT_LOGIN_METHODS = {'email', 'username'}

ACCOUNT_SIGNUP_FIELDS = [
    'email*',
    'password1*',
    'password2*'
]

# PROFILING
MIN_DURATION_PROFILER = 1
IGNORABLE_PROFILER_URLS = [
    re.compile(r'/media'),
    re.compile(r'/admin'),
    re.compile(r'logout'),
    re.compile(r'xyz'),
    re.compile(r'accounts/google/login/callback'),
]

# 404 ERRORS TO IGNORE
IGNORABLE_404_URLS = [
    re.compile(r'/functions/webhook\.js'),
    re.compile(r'/\.well-known/'),
    re.compile(r'apple-touch-icon'),
    re.compile(r'favicon\.ico'),
    re.compile(r'/wp-'),
    re.compile(r'/xmlrpc\.php'),
    re.compile(r'/\.env\.webhook'),
]

# PAYMENT SETTINGS
PAYMENT_SETTING_FOLDER = 'main/payment_settings/'

RECAPTCHA_PUBLIC_KEY = ''
RECAPTCHA_PRIVATE_KEY = ''

# max size of snippet
FIELD_SNIPPET_LIMIT = 150

# Cache timeout settings
# Maximum cache duration: 1 day (86400 seconds)
CACHE_TIMEOUT_1_DAY = 86400

# Logging configuration
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {name} {module} {funcName} {lineno} {message}',
            'style': '{',
        },
        'simple': {
            'format': '{levelname} {name} {funcName}: {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'simple',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': 'INFO',
    },
    'loggers': {
        'larpmanager': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': False,
        },
        'django': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': False,
        },
        'axes': {
            'handlers': ['console'],
            'level': 'WARNING',
            'propagate': False,
        },
        'deepl': {
            'handlers': ['console'],
            'level': 'WARNING',
            'propagate': False,
        },
        'django.security.DisallowedHost': {
            'handlers': [],
            'propagate': False,
        },
    },
}

AUTHENTICATION_BACKENDS = [
    'axes.backends.AxesStandaloneBackend',
    'django.contrib.auth.backends.ModelBackend',
]

# django-axes: brute-force protection on login
from datetime import timedelta  # noqa: E402

AXES_FAILURE_LIMIT = 5
AXES_COOLOFF_TIME = timedelta(minutes=30)
AXES_RESET_ON_SUCCESS = True
# lock the username/IP pair: a username alone would let anyone lock any account
AXES_LOCKOUT_PARAMETERS = [['username', 'ip_address']]

# client IP from the proxy-set header only (see RATELIMIT_IP_META_KEY), never X-Forwarded-For
AXES_CLIENT_IP_CALLABLE = 'larpmanager.utils.core.client_ip.get_client_ip'
