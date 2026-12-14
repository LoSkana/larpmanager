#!/bin/bash

# When run under pre-commit, stdout/stderr are captured and only shown on
# failure; redirect to the terminal so progress is visible while it runs.
if [ -e /dev/tty ] && [ -w /dev/tty ]; then
  exec >/dev/tty 2>&1
fi

source ./scripts/venv.sh

# Check code, skip if does not compile
python manage.py check
CHECK_EXIT_CODE=$?
if [ $CHECK_EXIT_CODE -ne 0 ]; then
  echo "Skipping translate: python manage.py check failed (Exit code: $CHECK_EXIT_CODE)"
  exit 1
fi

# remove show from test
sed -i 's/page_start(\(.*\), *show=True)/page_start(\1)/' larpmanager/tests/*.py

# remove incorrectly generated
find . -name "*.html.py" -type f -delete

python scripts/prepare_trans.py

cd larpmanager

django-admin makemessages --all --no-location -e html,txt,py,js

# remove confusing translation indications
find . -type f -name "*.po" -exec sed -i '/^#|/d' {} +
find . -type f -name "*.po" -exec sed -i '/^#~/d' {} +
find . -type f -name "*.po" -exec sed -i '/^"POT-Creation-Date:/d' {} +

cd ..

python manage.py translate

cd larpmanager

# check all .po file
find . -name "*.po" | while read -r file; do
  msgfmt --check-format "$file" -o /dev/null || {
    echo "Error in translation $file"
    exit 1
  }
done

django-admin compilemessages

cd ..
