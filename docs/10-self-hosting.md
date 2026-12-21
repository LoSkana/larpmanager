# Self-hosting

How to run LarpManager on your own servers. For the installation itself (Docker, Portainer, reverse proxy) see the [README](../README.md#quick-start-docker); this page covers what to configure afterwards in `main/settings/prod.py` (created from `main/settings/prod_example.py` on the first start of the container).

## Installation modes

Choose one of the two modes, depending on how many organizations the installation hosts.

| | Single organization | Multiple organizations |
|---|---|---|
| Setting | `SINGLE_ORGANIZATION = '<slug>'` | `MULTI_ORGANIZATION = True`, no `SINGLE_ORGANIZATION` |
| Main domain | Pages of that organization | Directory of the organizations and their coming events |
| Organization URLs | The main domain (any host) | `https://<slug>.<skin domain>/` |
| New organizations | Created in the admin | Registered by their organizers from the main page |
| Privacy policy | Text written by the organization | Policy of the installation, only with `MAIN_SITE_GDPR` |

`SINGLE_ORGANIZATION` and `MULTI_ORGANIZATION` cannot be set together: the application refuses to start (`ImproperlyConfigured`) if both are present. `prod_example.py` sets `SINGLE_ORGANIZATION = 'def'`: remove it for a multi-organization installation.

In both modes the pages presenting the LarpManager service (pricing, about us, blog, discover, demo funnel, donations, Discord) are not found; the help pages linked from the interface (guides, tutorials, key concepts) are kept.

`SINGLE_ORGANIZATION` was called `SLUG_ASSOC` before: installations whose `prod.py` still sets `SLUG_ASSOC` keep working, as it is read when `SINGLE_ORGANIZATION` is not set (and counts as it for the check above). Rename it when convenient.

### Single organization

1. Keep `SINGLE_ORGANIZATION` in `prod.py`, set to the slug of your organization (default `def`).
2. In the admin (`/admin/larpmanager/association/`), create the organization with that slug as URL identifier (see the README).
3. Every request, whatever its host, loads that organization: point your domain to the installation.
4. In the organization configuration, set its own mail server, so mails are not sent from `<slug>@larpmanager.com` (or set `MAIL_DEFAULT_SENDER`, see below).
5. Write the privacy policy in the organization texts.

### Multiple organizations

1. Remove `SINGLE_ORGANIZATION` (and `SLUG_ASSOC`, if present) from `prod.py` and set `MULTI_ORGANIZATION = True`.
2. Organizations are served at `https://<slug>.<domain>/`, where the domain is the one of their skin: point a wildcard DNS record (`*.example.org`) and your reverse proxy (with a wildcard certificate) to the installation.
3. Optionally set the `MAIN_SITE_*` settings of the main site (the directory and privacy pages on the main domain):

| Setting | Purpose |
|---|---|
| `MAIN_SITE_TITLE` | Title of the main site (default `LarpManager`) |
| `MAIN_SITE_LOGO` | Logo next to the title in the navigation bar (static file path or URL) |
| `MAIN_SITE_FAVICON` | Favicon and touch icon of the main site (static file path or URL) |
| `MAIN_SITE_IMPRINT_URL` | Link to the imprint, in the footer |
| `MAIN_SITE_GDPR` | Main switch of the privacy policy: link it in the footers (main site and organizations) and serve `/privacy/` (below). Off by default: no link is shown and `/privacy/` is not found, the other `MAIN_SITE_PRIVACY_*` settings are ignored |
| `MAIN_SITE_PRIVACY_URL` | Redirect the privacy page to an external policy (only with `MAIN_SITE_GDPR`) |
| `MAIN_SITE_PRIVACY_CONTROLLER` | Name and address of the data controller (first line used as name) |
| `MAIN_SITE_PRIVACY_EMAIL` | Address for privacy requests |
| `MAIN_SITE_PRIVACY_SERVERS_LOCATION` | Where the servers are, e.g. `Germany (European Union)`; the policy names no location if unset |
| `MAIN_SITE_PRIVACY_AUTHORITY_NAME`, `MAIN_SITE_PRIVACY_AUTHORITY_URL` | Supervisory authority |
| `MAIN_SITE_PRIVACY_PROCESSORS` | List of the service providers processing the data |
| `MAIN_SITE_PRIVACY_UPDATED` | Date of the last update of the policy |

With `MAIN_SITE_GDPR = True` and without `MAIN_SITE_PRIVACY_URL`, the privacy page shows the policy of the installation filled with the `MAIN_SITE_PRIVACY_*` data: `MAIN_SITE_PRIVACY_CONTROLLER` and `MAIN_SITE_PRIVACY_EMAIL` are then required, and the application refuses to start (`ImproperlyConfigured`) without them. Read it before going live: if it does not fit your installation, write your own policy and point `MAIN_SITE_PRIVACY_URL` to it.

The pages of the main domain use the layout `larpmanager/landing/multi_organization_base.html` (navigation bar with the title and logo, footer with contact, imprint and privacy links).

The main page and its list of coming events are cached for 5 minutes, and refreshed when an organization, skin, event or run is saved.

## Settings for every installation

These apply in both modes.

| Setting | Purpose | Default |
|---|---|---|
| `MAIL_DEFAULT_SENDER`, `MAIL_DEFAULT_SENDER_NAME` | Sender of the mails of organizations without their own mail server, and of the mails of the installation. Replies go to the main mail of the organization. | `info@larpmanager.com`, `<slug>@larpmanager.com` |
| `DELEGATED_EMAIL_DOMAIN` | Domain of the generated addresses of delegated accounts. They have no mailbox (their mails go to the main account): use a domain without real mailboxes, like `delegated.example.org`. | `larpmanager.com` |

Your mail server must accept `MAIL_DEFAULT_SENDER` as sender: many servers reject mails from `@larpmanager.com` addresses sent by other hosts.

## Uploaded media on S3 (optional)

By default uploaded files (images, PDFs, covers, profile pictures, editor uploads, albums, fonts) are stored on the server disk in `MEDIA_ROOT` (`/code/media` in the container). An installation can store them in an S3 bucket instead, for the whole installation (not per organization). Nothing changes unless `LM_S3_BUCKET` is set.

How it works:

- Uploads are stored below the slug of their organization (`<slug>/...`); files of no organization (e.g. member profile pictures) below `_shared/`. The data of an organization can be listed, sized, exported or deleted as a whole.
- The bucket stays private. File URLs stay `/media/<name>`: Django answers them with a redirect to a presigned URL, valid for `LM_S3_URL_EXPIRE` seconds. URLs already stored in texts, cached pages and sent mails keep working.
- Stylesheets and fonts (`.css`, `.woff`, `.woff2`, `.ttf`, `.otf`, `.eot`) are streamed by Django instead of redirected, as the Content-Security-Policy allows them only from the site itself.
- Generated files stay on the local disk in `MEDIA_ROOT`: organization and event skin CSS, PDFs, QR codes, bundles, and the local copies of bucket files used by the PDF generation (`MEDIA_ROOT/.s3cache/`, deleted by `automate` after 30 days and downloaded again when needed). Keep a persistent volume for `MEDIA_ROOT` also with S3.
- Replaced uploads are copied below `<organization>/bkp/` in the bucket, never served, and deleted by `automate` after 365 days.

| Setting | Purpose | Default |
|---|---|---|
| `LM_S3_BUCKET` | Name of the bucket; empty keeps the files on disk | `''` (environment variable `LM_S3_BUCKET`) |
| `LM_S3_REGION` | Region of the bucket | `eu-central-1` (environment variable `LM_S3_REGION`) |
| `LM_S3_URL_EXPIRE` | Validity of the presigned URLs, in seconds | `3600` (environment variable `LM_S3_URL_EXPIRE`) |

### Steps

1. Create a private bucket (block all public access). Files are written with server-side encryption (`AES256`) and no ACL.
2. Give the installation AWS credentials with this policy (replace `<bucket>`). They are read from the default AWS chain: instance profile or ECS task role, or the `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` environment variables. No secret goes into the settings.

    ```json
    {
      "Version": "2012-10-17",
      "Statement": [
        {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], "Resource": "arn:aws:s3:::<bucket>/*"},
        {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": "arn:aws:s3:::<bucket>"}
      ]
    }
    ```

3. Set `LM_S3_BUCKET` and `LM_S3_REGION`, as environment variables of the container (`environment:` in `docker-compose.yml`) or in `prod.py`.
4. Let the web server pass `/media/` to Django for files not found on disk. With the nginx of the Docker installation (`scripts/default.conf`), replace the `/media/` location with the following, keeping the security headers of uploaded files:

    ```nginx
    location ^~ /media/.s3cache/ {
        return 404;
    }

    location /media/ {
        root /code;
        try_files $uri @app;
        access_log off;
        add_header X-Content-Type-Options "nosniff" always;
        add_header Content-Security-Policy "sandbox; default-src 'none'; img-src 'self' data:; media-src 'self'; style-src 'unsafe-inline'" always;
        add_header Content-Disposition $media_disposition always;
    }

    location @app {
        proxy_pass http://main:8264;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
    ```

5. Restart the container, so the new storage and the `/media/` view are loaded.
6. If the installation already has uploads, copy them to the bucket. First list what would be copied, then copy:

    ```bash
    docker exec -it larpmanager python manage.py media_to_s3 --dry-run
    docker exec -it larpmanager python manage.py media_to_s3
    ```

    The command copies each file below its organization, updates the references in the database (file fields, configuration files, answers to file questions) and generates the missing thumbnails (`--no-thumbnails` to skip). It can be run again: files already in the bucket are skipped. Local files are kept: delete them from `MEDIA_ROOT` only after checking the site, and never delete the generated files listed above.
7. Check an organization page with images, an uploaded font and a character sheet PDF.

To go back to the local disk, the files have to be copied back from the bucket and the references in the database updated by hand: there is no command for it.
