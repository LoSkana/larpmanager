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
