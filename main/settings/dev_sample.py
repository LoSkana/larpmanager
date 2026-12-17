SINGLE_ORGANIZATION = 'def'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': 'larpmanager',
        'USER': 'larpmanager',
        'PASSWORD': 'larpmanager',
        'HOST': 'localhost',
        'PORT': '5432',
    }
}

DEBUG_TOOLBAR = False

DEEPL_API_KEY = '???'

ANTHROPIC_API_KEY = '???'

# To test the chat assistant without an API key: set ANTHROPIC_API_KEY = None,
# run "ant auth login" once, and enable this
ANTHROPIC_USE_LOCAL_LOGIN = False

# Optional: use an authenticated Codex or Claude CLI for translation
# LLM_TRANSLATION_AGENT = 'codex'
# LLM_TRANSLATION_MODEL = None
# LLM_TRANSLATION_MAX_TOKENS = 4000

# To enable Amazon SES for email sending (optional):
# AWS_SES_ACCESS_KEY_ID = 'your-access-key-id'
# AWS_SES_SECRET_ACCESS_KEY = 'your-secret-access-key'
# AWS_SES_REGION_NAME = 'us-east-1'
# AWS_SES_CONFIGURATION_SET = 'larpmanager'
# AWS_SNS_TOPIC_ARN = 'arn:aws:sns:us-east-1:000000000000:larpmanager-ses'

# CREATE DATABASE larpmanager;
# CREATE USER larpmanager WITH PASSWORD 'larpmanager';
# ALTER USER larpmanager CREATEDB;
# ALTER DATABASE larpmanager OWNER TO larpmanager;
# GRANT ALL PRIVILEGES ON DATABASE larpmanager TO larpmanager;

ADMINS = [
    ('test', 'test@test.it')
]

# Never send event reports from tests and development
EVENT_REPORT = None
