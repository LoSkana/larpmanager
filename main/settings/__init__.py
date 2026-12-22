import sys

from django.core.exceptions import ImproperlyConfigured

from .base import *

RUNNING_PYTEST = 'pytest' in sys.modules or any('pytest' in arg for arg in sys.argv)

if os.getenv('CI') == 'true' or os.getenv('GITHUB_ACTIONS') == 'true':
    from .test import *
    COMPRESS_ENABLED = True
elif RUNNING_PYTEST:
    from .test import *
else:
    if 'env' in os.environ:
        if os.environ['env'] == 'prod':
            from .prod import *
        elif os.environ['env'] == 'staging':
            from .staging import *
        if SECRET_KEY == 'changeme':
            msg = 'SECRET_KEY is a publicly known example value: set a fresh secret key'
            raise ImproperlyConfigured(msg)
    else:
        from .dev import *
        SECRET_KEY = SECRET_KEY or 'insecure-dev-key'

if not SECRET_KEY:
    msg = 'SECRET_KEY is not set: define it in the environment or in the settings'
    raise ImproperlyConfigured(msg)

# Uploaded media on S3, after the settings of the environment so that they can set the bucket too
if LM_S3_BUCKET:
    STORAGES = {
        **STORAGES,
        'default': {
            'BACKEND': 'larpmanager.utils.io.s3_storage.MediaS3Storage',
            'OPTIONS': {
                'bucket_name': LM_S3_BUCKET,
                'region_name': LM_S3_REGION,
                'signature_version': 's3v4',
                'addressing_style': 'virtual',
                'default_acl': None,
                'file_overwrite': False,
                'querystring_auth': True,
                'querystring_expire': LM_S3_URL_EXPIRE,
                'object_parameters': {'ServerSideEncryption': 'AES256'},
            },
        },
    }
