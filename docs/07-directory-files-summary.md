#  Directory and File Summaries


### larpmanager/accounting/

The accounting directory contains the financial core, handling all payment processing, invoice management, and financial transactions. Key modules include balance.py for comprehensive financial reporting and member balance calculations, gateway.py for multi-provider payment integration (PayPal, Stripe, Redsys, SumUp, Satispay), payment.py for payment processing workflows, registration.py for ticket pricing and payment schedules, invoice.py for invoice generation and CSV reconciliation, token_credit.py for credit balance management, and vat.py for VAT calculations. This subsystem integrates with the registration system for event payments, member management for membership fees, and provides comprehensive accounting reports with revenue/cost tracking, installment handling, refund processing, and automated payment verification.

**balance.py**: Member balance calculation utilities. Calculates run accounting with revenue/costs/balance, processes expenses, inflows, outflows, payments, refunds, tokens, credits, and generates association-wide financial reports.

**base.py**: Base accounting utilities and payment gateway integration. Checks registration provisional status, decrypts payment details, and handles pre-save operations for payment and collection accounting items.

**gateway.py**: Payment gateway integration for PayPal, Stripe, Redsys, SumUp, and Satispay. Handles payment form generation, webhook processing, signature verification, and transaction processing for multiple payment providers.

**invoice.py**: Invoice generation and CSV import/export utilities. Verifies payments from CSV uploads against pending invoices and processes received payments with status updates and financial detail tracking.

**member.py**: Member accounting utilities for managing membership fees and credits. Gathers comprehensive accounting info including registration history, payment status, membership fees, donations, collections, and token/credit balances.

**payment.py**: Payment processing and management utilities. Handles payment form creation, fee calculation, invoice generation, gateway integration, payment receipt processing, and accounting item creation for various payment types.

**registration.py**: Registration accounting utilities for ticket pricing and payment calculation. Handles registration fees, discounts, payment schedules, quotas, installments, cancellations, refunds, and comprehensive accounting updates.

**token_credit.py**: Token and credit balance management for member registrations. Automatically applies available tokens/credits to payments, handles overpayments, and maintains member balance tracking across the association.

**vat.py**: VAT calculation utilities for payment accounting. Computes VAT for payments by splitting between ticket and options portions, applying different VAT rates to each based on association configuration.

### larpmanager/admin/

Django admin interface configuration providing web-based administration for all models. Contains admin.py files organized by domain: access.py for permissions and roles, accounting.py for financial records, associations.py for organization management, events.py for event/run configuration, members.py for user accounts, registrations.py for sign-ups, character.py and writing.py for story elements, miscellanea.py for auxiliary features, and base.py with shared admin utilities. Includes import/export functionality, autocomplete fields, custom filters, inline editing, and CSRF-aware TinyMCE integration for rich text fields. This layer provides staff users with comprehensive CRUD operations and bulk management tools for all system entities.

**access.py**: Django admin configuration for access control models including PermissionModule, AssociationRole, AssociationPermission, EventRole, and EventPermission with import/export functionality.

**accounting.py**: Django admin configuration for accounting and payment models. Provides admin interfaces for invoices, accounting items (payments, expenses, inflows, outflows, discounts, donations, collections, memberships, transactions), refunds, and e-invoices.

**associations.py**: Django admin configuration for association and organization models including Association, AssociationConfig, AssociationText, AssociationTranslation, and AssociationSkin with search and filtering capabilities.

**base.py**: Base admin classes for models. Provides DefModelAdmin with import/export, CSRFTinyMCEModelAdmin for HTML fields, autocomplete filters, and admin interfaces for Feature, FeatureModule, PaymentMethod, and Log models.

**casting.py**: Django admin configuration for casting-related models including Quest, QuestType, Casting, and CastingAvoid with autocomplete fields and filtering by event, run, and member.

**character.py**: Django admin configuration for character and writing models including Character, CharacterConfig, WritingQuestion, WritingOption, WritingChoice, WritingAnswer, Relationship, AbilityPx, AbilityTypePx, and DeliveryPx with search and filtering.

**events.py**: Django admin configuration for event management models including Event, EventConfig, Run, RunConfig, EventText, PreRegistration, and ProgressStep with association and event filtering capabilities.

**larpmanager.py**: Django admin configuration for platform models including FAQ, Tutorials, Guides, Showcase, Profiler, Discover, Reviews, Tickets, and PublisherApiKey with CSRF-aware TinyMCE editors.

**members.py**: Django admin configuration for member-related models including custom User admin, Member, MemberConfig, Membership, VolunteerRegistry, Vote, and Badge with search, filtering, and admin links between related models.

**miscellanea.py**: Django admin configuration for miscellaneous models including Contact, ChatMessage, Album, AlbumImage, Workshop modules/questions/options, HelpQuestion, Warehouse (containers, tags, items, areas, assignments), ShuttleService, Util, PlayerRelationship, Email, and OneTimeContent/Tokens.

**registrations.py**: Django admin configuration for registration-related models including Registration, RegistrationTicket, RegistrationSection, RegistrationQuestion, RegistrationOption, RegistrationChoice, RegistrationAnswer, and RegistrationCharacterRel with inline editing and filtering.

**writing.py**: Django admin configuration for writing and story models including TextVersion, Plot, PlotCharacterRel, Faction, Trait, Handout, HandoutTemplate, Prologue, PrologueType, AssignmentTrait, and SpeedLarp with event and character filtering.

### larpmanager/cache/

Caching layer utilities providing Redis-backed performance optimization throughout the application. Modules include config.py for configuration value caching, feature.py for feature flag lookups, permission.py for access control checks, role.py for role memberships, association.py and event_text.py for organization data, registration.py for payment calculations, character.py for character data, links.py for sidebar navigation, and various specialized caches. This directory implements a consistent caching strategy that reduces database queries for frequently accessed data, supports multi-tenant isolation, handles cache invalidation through Django signals, and significantly improves response times for permission checks, configuration lookups, and navigation generation across the platform.

**accounting.py**: Cache utilities for accounting-related data queries and aggregations.

**association.py**: Cache functions for association data including features, config, payment methods, and organizational details.

**association_text.py**: Caching utilities for association custom text content retrieval.

**association_translation.py**: Translation cache management for association-specific i18n overrides.

**button.py**: Cache utilities for navigation button and link generation.

**character.py**: Character data caching functions for efficient retrieval.

**config.py**: Configuration value caching for association, event, run, and member-level settings with Redis support.

**event_text.py**: Event custom text caching utilities.

**feature.py**: Feature flag caching for association and event-level feature availability checks.

**fields.py**: Field metadata caching utilities.

**larpmanager.py**: Platform-level caching for global data.

**links.py**: Link generation and caching for sidebar navigation and event links.

**permission.py**: Permission checking cache for association and event-level access control.

**registration.py**: Registration data caching for payment and status calculations.

**rels.py**: Relationship data caching utilities.

**role.py**: Role membership caching for access control.

**run.py**: Run data caching for event instance information.

**skin.py**: Theme and skin caching for visual customization.

**text_fields.py**: Text field content caching.

**wwyltd.py**: "What Would You Like To Do" menu caching utilities.

### larpmanager/forms/

Django forms package containing all user input validation and form processing logic. Organized by domain with accounting.py for payment and invoice forms, association.py for organization settings, event.py for event creation and configuration, member.py for user profiles, registration.py for event sign-ups, character.py for character creation, writing.py for story elements, experience.py for progression systems, config.py for settings management, warehouse.py for inventory, and miscellanea.py for auxiliary features. Includes utils.py with shared form utilities and CSRF-aware TinyMCE widgets for rich text editing. Forms handle validation, cleaning, and saving of model data with custom widgets, dynamic field generation based on configuration, and integration with the permission system.

**accounting.py**: Django forms for accounting including invoice submission, payment methods, refund requests, discounts, expenses, donations, collections, and VAT management.

**association.py**: Forms for association management including settings, configurations, text customization, and organizational details.

**base.py**: Base form classes and utilities for forms.

**character.py**: Forms for character creation, editing, and management.

**config.py**: Configuration management forms for association, event, run, and member settings.

**event.py**: Event creation and management forms including runs, tickets, registration questions, and event configurations.

**experience.py**: Forms for experience point systems, abilities, and character progression.

**feature.py**: Feature flag management forms.

**larpmanager.py**: Platform-level forms for FAQ, tutorials, guides, and support tickets.

**member.py**: Member profile, registration, and account management forms.

**miscellanea.py**: Miscellaneous forms for albums, workshops, warehouse, shuttle services, and other features.

**registration.py**: Registration forms for event sign-up, ticket selection, payment options, and registration questions.

**utils.py**: Form utility functions and CSRF-aware TinyMCE widget for rich text editing.

**warehouse.py**: Forms for warehouse inventory management.

**writing.py**: Forms for character backgrounds, plots, factions, prologues, and story elements.

### larpmanager/mail/

Email notification system handling all automated and manual email communications. Core modules include base.py with template rendering and email sending utilities, accounting.py for payment confirmations and invoice notifications, registration.py for signup status and payment reminders, member.py for member-related notifications, and remind.py for automated deadline and event reminders. Integrates with Django's email backend, uses template-based email generation with HTML and plain text versions, supports bulk email operations for association-wide communications, handles transactional emails for payment gateways, and provides comprehensive notification workflows for registration status changes, payment confirmations, and scheduled reminders through the automate management command.

**accounting.py**: Email templates and sending functions for accounting-related notifications.

**base.py**: Base email utilities and template rendering functions.

**member.py**: Member-related email notifications.

**registration.py**: Registration status and payment reminder emails.

**remind.py**: Automated reminder emails for deadlines and events.

### larpmanager/management/commands/

Django management commands for administrative operations and automation. Key commands include automate.py for daily scheduled tasks (payment verification, deadline reminders, background processing), reset.py and init_db.py for database initialization with test fixtures, dump_test.py for exporting test data to SQL, export_features.py and import_features.py for feature flag fixture management, translate.py for DeepL API translation updates, backup.py for database and media backups, check_payments.py for payment verification, assocs_mail.py for bulk member emails, and utils.py with shared utilities. These commands support development workflows, production maintenance, automated scheduling, deployment processes, and testing infrastructure, providing essential tools for platform administration and operational tasks.

**assocs_mail.py**: Management command to send bulk emails to association members.

**automate.py**: Automated daily tasks including payment checks, deadline reminders, and background processing.

**backup.py**: Database and media backup management command.

**check_payments.py**: Payment verification and processing command.

**dump_test.py**: Export test database fixtures to SQL file. Normalizes dynamic values (dates, passwords, media tokens) so repeated dumps are identical; `--check` dumps twice and fails if the dumps differ.

**media_to_s3.py**: Copies the uploaded media files from MEDIA_ROOT to the S3 bucket (`LM_S3_BUCKET`), below the slug of their organization (`_shared/` for files of no organization), updates the file fields, config file values and file answers, then generates the missing thumbnails. Idempotent, `--dry-run` lists the copies; local files are kept. Generated skin CSS always stays in the local media root.

**export_features.py**: Export feature flags and permissions to JSON fixtures.

**import_features.py**: Import feature flags and permissions from JSON fixtures.

**init_db.py**: Initialize database with default data and test fixtures.

**reset.py**: Reset database to test state with sample data.

**translate.py**: Update translations using DeepL API integration.

**utils.py**: Utility functions for management commands.

### larpmanager/middleware/

Django middleware components handling request/response processing and cross-cutting concerns. Includes association.py for multi-tenant context management that identifies the active organization, locale.py for language detection and i18n, translation.py for association-specific translation overrides, url.py for URL-based access control and permission enforcement, token.py for API authentication, profiler.py for performance monitoring and request timing, exception.py for global error handling, broken.py for 404/broken link handling, and base.py with shared utilities. This layer runs on every request, establishing tenant context, enforcing permissions, handling authentication, applying translations, and collecting performance metrics, serving as the foundation for multi-tenancy and security.

**association.py**: Middleware for multi-tenant association context management.

**base.py**: Base middleware classes and utilities.

**broken.py**: Error handling middleware for broken links and missing resources.

**exception.py**: Global exception handling middleware.

**locale.py**: Locale and language detection middleware.

**profiler.py**: Performance profiling middleware for request timing.

**token.py**: Token-based authentication middleware for API access.

**translation.py**: Custom translation middleware for association-specific overrides.

**url.py**: URL access control middleware for permission checking.

### larpmanager/migrations/

Django ORM database migration files tracking schema evolution from initial creation through current version (0001_initial.py through 0108_alter_membership_status.py). Each migration represents a specific database change including table creation, field additions/modifications, foreign key relationships, index optimization, constraint updates, and data migrations. These files provide version control for the database schema, enable automated deployment of schema changes, support rollback capabilities, maintain referential integrity, and document the complete history of database structure evolution. Critical for maintaining database consistency across development, testing, and production environments.

### larpmanager/models/

Django ORM models defining the database schema and business logic. Core models include association.py for multi-tenant organizations, event.py for LARP events and runs, member.py for user accounts and memberships, registration.py for event sign-ups and tickets, accounting.py for financial transactions and invoices, character.py and writing.py for story elements, access.py for role-based permissions, form.py for dynamic questionnaires, experience.py for progression systems, casting.py for character assignments, and miscellanea.py for auxiliary features. Models define database tables, relationships, validation rules, custom managers, and business logic methods. Includes signals.py for event-driven updates and cache invalidation, and utils.py for shared model utilities.

**access.py**: Access control models including Feature, PermissionModule, AssociationPermission, AssociationRole, EventPermission, and EventRole for role-based permissions.

**accounting.py**: Accounting models for financial tracking including PaymentInvoice, AccountingItem types (Payment, Transaction, Expense, Outflow, Inflow, Membership, Donation, Collection, Discount, Other), Discount, RefundRequest, Collection, ElectronicInvoice, and RecordAccounting.

**association.py**: Association (organization) models including Association, AssociationConfig, AssociationText, AssociationTranslation, and AssociationSkin for multi-tenant organization management.

**base.py**: Base model classes including BaseModel, Feature, FeatureModule, PaymentMethod, and PublisherApiKey with common fields and utilities.

**casting.py**: Casting and character assignment models including Casting, CastingAvoid, Quest, QuestType, and AssignmentTrait for player-character assignments.

**event.py**: Event models including Event, EventConfig, EventText, Run, RunConfig, ProgressStep, and PreRegistration for LARP event management.

**experience.py**: Experience point system models including AbilityTypePx, AbilityPx, RulePx, and DeliveryPx for character progression tracking.

**form.py**: Dynamic form models including RegistrationQuestion, RegistrationOption, RegistrationChoice, RegistrationAnswer, WritingQuestion, WritingOption, WritingChoice, and WritingAnswer for customizable questionnaires.

**larpmanager.py**: Platform models including LarpManagerFaq, LarpManagerFaqType, LarpManagerTutorial, LarpManagerGuide, LarpManagerShowcase, LarpManagerProfiler, LarpManagerDiscover, LarpManagerReview, and LarpManagerTicket for site management.

**member.py**: Member models including Member (custom user), MemberConfig, Membership, Badge, VolunteerRegistry, Vote, and Log for user account management and organization membership tracking.

**miscellanea.py**: Miscellaneous models: Contact, ChatMessage, Album/Image/Upload, Workshop (Module/Question/Option/MemberRel), HelpQuestion, Warehouse (Container/Tag/Item/Area/Assignment), ShuttleService, Util, PlayerRelationship, Email, OneTimeContent/AccessToken.

**registration.py**: Registration models including Registration, RegistrationTicket, RegistrationSection, RegistrationCharacterRel, RegistrationInstallment, and RegistrationSurcharge for event sign-up and payment tracking.

**signals.py**: Django signal handlers for model save/delete events, cache invalidation, email notifications, and accounting updates.

**utils.py**: Model utility functions for file paths, unique code generation, and common operations.

**writing.py**: Story and character models including Character, CharacterConfig, Plot, PlotCharacterRel, Faction, Trait, Handout, HandoutTemplate, Prologue, PrologueType, SpeedLarp, TextVersion, and Relationship for narrative content management.

### larpmanager/templatetags/

Custom Django template tags and filters for template rendering logic. Contains show_tags.py with custom tags for permission checks, UI element rendering, conditional display logic, and template utilities. These tags extend Django's template language with specific functionality, enabling permission-based rendering, complex UI components, navigation generation, feature flag checks, and custom formatting directly in templates. Provides a clean separation between view logic and presentation while maintaining access to complex application logic within templates. Used extensively throughout HTML templates for dynamic content rendering based on user roles, features, and context.

**show_tags.py**: Custom template tags for rendering UI elements, permissions checks, and conditional display logic.

### larpmanager/tests/

Comprehensive test suite with Playwright E2E tests and pytest unit tests. The tests directory is organized into two main subdirectories: playwright/ for end-to-end browser automation tests covering complete user workflows, and unit/ for isolated component testing of specific functions and business logic. Includes utils.py with shared test utilities and fixtures. Tests use pytest framework with Django integration, database fixtures loaded from SQL dumps, and markers for categorization (@pytest.mark.e2e, @pytest.mark.slow). The test suite validates all major features including registration, payments, accounting, character management, event organization, and administrative operations across different user roles and permissions.

#### larpmanager/tests/playwright/ (E2E Tests)

End-to-end test suite using Playwright for browser automation testing. Contains comprehensive functional tests covering user workflows, accounting processes, registration flows, payment handling, character management, event organization, executive features, and administrative tasks. Key test files include signup and payment tests, accounting verification, role management, feature availability, form creation and editing, bulk operations, PDF generation, and complex multi-step workflows. Tests verify complete user journeys from registration through payment, character creation, and event participation. Uses fixtures for database state, supports parallel execution, includes visual regression testing, and validates integration between frontend and backend across all user roles.

#### larpmanager/tests/unit/ (Unit Tests)

Unit test suite using pytest for isolated component testing. Contains focused tests for specific functions and modules including test_accounting_functions.py for financial calculations, test_balance_functions.py for balance computations, test_registration_functions.py for signup logic, test_payment_invoice_vat.py for VAT calculations, test_token_credit_functions.py for credit systems, test_experience_functions.py for progression, test_member_base_functions.py for user utilities, and various signal tests for event handlers. Tests use database fixtures, mock external dependencies, verify cache invalidation, validate business logic, and ensure correct behavior of utility functions in isolation. Provides fast feedback for development and maintains code quality.

### larpmanager/urls/

URL routing configuration mapping URLs to views. Contains event.py for public event pages, exe.py for organization-wide executive views, orga.py for event-specific organizer views, user.py for user-facing pages, lm.py for platform pages, and sitemap.py for XML sitemap generation. URL patterns follow RESTful conventions with path parameters for tenant identification (association slug), event/run references, and object IDs. Supports multi-tenant routing with organization-specific URL prefixes, permission-based access control through middleware, and clean URL structures. Organizes routes by user role and feature area, maintaining clear separation between executive, organizer, and participant interfaces.

**__init__.py**: Package initialization for URL routing.

**event.py**: URL patterns for public event pages.

**exe.py**: URL patterns for executive (organization-wide) views.

**lm.py**: URL patterns for platform pages.

**orga.py**: URL patterns for organizer (event-specific) views.

**sitemap.py**: XML sitemap generation URLs.

**user.py**: URL patterns for user-facing pages.

### larpmanager/utils/

Utility modules providing shared functionality across the application. Organized into specialized subdirectories: auth/ for authentication and authorization, core/ for essential utilities, io/ for file operations, larpmanager/ for platform-specific features, profiler/ for performance monitoring, services/ for business logic orchestration, and users/ for user-related utilities. These modules implement cross-cutting concerns, reusable business logic, and common operations used throughout views, models, and other components. Provides a clean separation of concerns with domain-specific utilities, supporting maintainability and code reuse across the application.

#### larpmanager/utils/auth/

Authentication and authorization utilities. Contains adapter.py for django-allauth Google SSO integration, backend.py for custom authentication backends, permission.py for permission checking utilities and decorators, and admin.py for administrative authentication. Provides role-based access control helpers, permission decorators for views, custom authentication flows, SSO integration, and permission checking functions used throughout the application. Integrates with Django's auth system while extending it with specific role and feature-based permissions, supporting both traditional authentication and third-party OAuth providers.

**adapter.py**: Django-allauth adapter for Google SSO integration.

**admin.py**: Admin authentication utilities.

**backend.py**: Custom authentication backends.

**permission.py**: Permission checking utilities and decorators.

#### larpmanager/utils/core/

Core utility functions used throughout the application. Contains base.py for context management and payment details, codes.py for unique identifier generation, common.py for date processing and text manipulation, context_processors.py for Django template context, exceptions.py for custom exception classes, paginate.py for pagination utilities, and validators.py for custom form validators. Provides essential utilities for request context handling, code generation for registrations and payments, date calculations, text cleaning, data validation, and common operations. These utilities form the foundation for business logic throughout the application, ensuring consistent handling of common tasks.

**base.py**: Base utility functions for context, payment details, and common operations.

**codes.py**: Code generation utilities for unique identifiers.

**common.py**: Common utility functions for dates, text processing, and data cleaning.

**context_processors.py**: Django context processors for template rendering.

**exceptions.py**: Custom exception classes.

**paginate.py**: Pagination utilities.

**validators.py**: Custom form and field validators.

#### larpmanager/utils/io/

Input/output utilities for file operations. Contains download.py for file download handling, pdf.py for PDF generation using ReportLab, and upload.py for file upload validation and processing. Handles document generation for invoices, character sheets, event materials, and reports. Manages file uploads for images, documents, and bulk data imports. Provides consistent file handling with validation, security checks, format conversion, and storage management. Integrates with Django's file storage backend and supports both local and cloud storage configurations for media files.

**download.py**: File download utilities.

**media.py**: Helpers for uploaded media stored locally or on S3: organization of an instance and storage prefix (`<slug>/`, `_shared/`), local copies of S3 files for code needing a path (Pillow, PDF generation in `MEDIA_ROOT/.s3cache/`), moves and sizes through the storage API.

**s3_storage.py**: `MediaS3Storage`, the S3 storage enabled for the whole installation by `LM_S3_BUCKET` (`LM_S3_REGION`, `LM_S3_URL_EXPIRE`). The bucket stays private: file URLs stay `/media/<name>` and `views/media.py` answers them with a redirect to a presigned URL, or with the local file for generated files (PDFs, QR codes) kept in MEDIA_ROOT. Credentials come from the default AWS chain (task role).

**pdf.py**: PDF generation utilities using ReportLab.

**upload.py**: File upload handling and validation.

#### larpmanager/utils/larpmanager/

Specific utilities for platform features. Contains query.py for database query optimization with select_related and prefetch_related helpers, tasks.py for background task management using django4-background-tasks, ticket.py for support ticket generation and management, and tutorial.py for onboarding and tutorial workflows. Provides platform-level utilities for performance optimization, asynchronous processing, user support, and guided workflows. These utilities support advanced features like automated background processing, query performance optimization, and integrated help systems.

**query.py**: Database query optimization utilities.

**tasks.py**: Background task utilities using django4-background-tasks.

**ticket.py**: Ticket generation and management utilities.

**tutorial.py**: Tutorial and onboarding utilities.

#### larpmanager/utils/profiler/

Performance profiling utilities for monitoring application performance. Contains signals.py for custom profiling signals and receivers.py for signal handlers that collect performance metrics. Integrates with middleware to track request timing, database query counts, cache hit rates, and response times. Stores profiling data in LarpManagerProfiler model for analysis. Enables performance monitoring in production, identifies bottlenecks, supports optimization efforts, and provides visibility into system performance across different features and user workflows.

**receivers.py**: Signal receivers for performance profiling.

**signals.py**: Custom signals for profiling events.

#### larpmanager/utils/services/

Service layer providing business logic orchestration. Contains association.py for organization management, event.py for event operations, character.py for character management, writing.py for story services, experience.py for progression systems, einvoice.py for electronic invoice generation, edit.py for content editing workflows, bulk.py for bulk operations, and miscellanea.py for auxiliary services. Implements complex business workflows that span multiple models, coordinates transactions, handles external integrations, and provides reusable business logic. This layer sits between views and models, encapsulating domain logic and maintaining separation of concerns.

**association.py**: Association management services.

**bulk.py**: Bulk operation services.

**character.py**: Character management services.

**edit.py**: Content editing services.

**einvoice.py**: Electronic invoice generation services.

**event.py**: Event management services.

**experience.py**: Experience point management services.

**miscellanea.py**: Miscellaneous services.

**writing.py**: Writing and story management services.

#### larpmanager/utils/users/

User-related utility functions. Contains member.py for member utilities including badge assignment, registration.py for registration workflow helpers, fiscal_code.py for Italian fiscal code validation and generation, and deadlines.py for deadline calculation and checking. Provides specialized utilities for user management, registration processing, compliance with Italian regulations, and time-based access control. These utilities support member account operations, registration workflows, fiscal compliance, and deadline enforcement throughout the application.

**deadlines.py**: Deadline calculation and checking utilities.

**fiscal_code.py**: Italian fiscal code validation and generation.

**member.py**: Member utility functions including badge assignment.

**registration.py**: Registration utility functions.

### larpmanager/views/

Django views handling HTTP requests and responses. Organized into subdirectories by user role: exe/ for organization-wide executive views, orga/ for event-specific organizer views, and user/ for participant-facing views. Root level contains api.py for external integrations, auth.py for login/logout/signup, base.py with base view classes and mixins, larpmanager.py for platform pages (FAQ, tutorials, guides), and manage.py for admin operations. Views implement business logic, handle form processing, enforce permissions, render templates, and coordinate with models and services to fulfill user requests across all platform features.

**api.py**: API views for external integrations.

**auth.py**: Authentication views for login, logout, signup.

**base.py**: Base view classes and mixins.

**larpmanager.py**: Platform pages views (FAQ, tutorials, guides).

**manage.py**: Management views for admin operations.

#### larpmanager/views/exe/ (Executive/Organization Views)

Executive (organization-wide) views for association management. Contains accounting.py for organization-level financial reports and operations, association.py for organization settings and configuration, event.py for event creation and management across the organization, member.py for member management and roles, and miscellanea.py for auxiliary features like workshops and albums. These views require AssociationPermission and handle organization-wide operations including member management, event creation, financial oversight, organizational settings, and cross-event reporting. Provide executive dashboard functionality for association administrators with comprehensive oversight and management capabilities.

**accounting.py**: Organization-wide accounting views.

**association.py**: Association management views.

**event.py**: Organization event management views.

**member.py**: Organization member management views.

**miscellanea.py**: Miscellaneous organization views.

#### larpmanager/views/orga/ (Organizer/Event Views)

Organizer (event-specific) views for event management. Contains accounting.py for event financial management, casting.py for character assignment, character.py for participant character management, copy.py for event templating, event.py for event configuration, experience.py for progression systems, form.py for registration and writing forms, member.py for participant management, miscellanea.py for auxiliary features, pdf.py for document generation, registration.py for signup management, and writing.py for story elements. These views require EventPermission and handle event-specific operations including registration management, character casting, story development, financial tracking, and event configuration. Provide organizer dashboard for event coordinators.

**accounting.py**: Event-specific accounting views.

**casting.py**: Character casting and assignment views.

**character.py**: Character management views for events.

**copy.py**: Event/run copying and templating views.

**event.py**: Event editing and configuration views.

**experience.py**: Experience point management views.

**form.py**: Form builder and configuration views.

**member.py**: Event participant management views.

**miscellanea.py**: Miscellaneous event management views.

**pdf.py**: PDF generation views for event materials.

**registration.py**: Registration management views.

**writing.py**: Story and writing management views.

#### larpmanager/views/user/ (User-Facing Views)

User-facing views for participants and public pages. Contains accounting.py for payment and balance viewing, casting.py for casting preferences, character.py for character creation and editing, event.py for event browsing and information, member.py for profile management, miscellanea.py for auxiliary features, onetime.py for one-time content access, pdf.py for document downloads, and registration.py for event signup and ticket purchasing. These views provide the participant interface for event discovery, registration, character management, payment processing, and profile settings. Accessible to all members with appropriate permissions, forming the primary user experience for LARP participants.

**accounting.py**: User payment and balance views.

**casting.py**: User casting preference views.

**character.py**: User character views and forms.

**event.py**: Public event browsing views.

**member.py**: User profile and settings views.

**miscellanea.py**: Miscellaneous user features.

**onetime.py**: One-time content access views.

**pdf.py**: User PDF download views.

**registration.py**: Event registration and signup views.

## main/

**asgi.py**: ASGI configuration for async server deployment.

**urls.py**: Root URL configuration importing all app URL patterns.

**wsgi.py**: WSGI configuration for production server deployment.

### main/settings/

**__init__.py**: Settings package initialization that loads environment-specific configuration.

**base.py**: Base Django settings shared across all environments including installed apps, middleware, database config, static files, i18n, caching, and third-party integrations.

**dev_sample.py**: Sample development settings template with debug enabled, local database, and development-specific configurations.

**prod_example.py**: Sample production settings template with security hardening, database pooling, Redis caching, and production optimizations.

**test.py**: Test environment settings with in-memory database, disabled migrations for speed, and test-specific configurations.

## scripts/

**analyze_functions.py**: Code analysis script for function complexity metrics.

**prepare_trans.py**: Prepare translation files for DeepL API processing.

**update_trans.py**: Update translation files with DeepL API results.
