import os

from .base import *

SECRET_KEY = 'insecure-test-key'

SINGLE_ORGANIZATION = 'def'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': 'larpmanager',
        'USER': 'larpmanager',
        'PASSWORD': 'larpmanager',
        "HOST": os.getenv("DB_HOST", "localhost"),
        'PORT': '5432'
   }
}

name = os.getenv("POSTGRES_DB","larp_test")
worker = os.getenv("PYTEST_XDIST_WORKER")
if worker:
    DATABASES["default"]["NAME"] = f"{name}_{worker}"
    if worker.startswith("gw"):
        # pytest-django appends the xdist worker suffix: reuse the databases loaded by create_dbs.sh
        # instead of building the schema again in each worker
        DATABASES["default"]["TEST"] = {"NAME": name}

STATIC_ROOT = os.path.join(BASE_DIR, '../static')

COMPRESS_ENABLED = False

# The live server finds the static files in their source folders, where the hashed names do not exist
STORAGES = {
    **STORAGES,
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}

AUTO_BACKGROUND_TASKS = True

DEBUG = False

DEBUG_UUID = True
MAILERS = {
    'default': {
        'BACKEND': 'django.core.mail.backends.locmem.EmailBackend',
    },
}
CELERY_TASK_ALWAYS_EAGER = True

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': 'WARN',
    },
}

FORMS_URLFIELD_ASSUME_HTTPS = True

TINYMCE_DISABLED = True

ADMINS = [
    ('test', 'test@test.it')
]
