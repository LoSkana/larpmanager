"""Integration tests for email sending system."""

from email.header import decode_header, make_header
from email.utils import parseaddr
from unittest.mock import Mock, patch

import pytest

from larpmanager.mail.backends import SESEmailBackend, SMTPEmailBackend
from larpmanager.mail.factory import EmailConnectionFactory
from larpmanager.models.association import AssociationConfig
from larpmanager.models.miscellanea import EmailContent, EmailRecipient
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.larpmanager.tasks import (
    MailHeaders,
    _build_email_message,
    _prepare_email_metadata,
    my_send_mail_bkg,
    my_send_simple_mail,
    send_mail_exec,
)


class TestEmailMetadataPreparation(BaseTestCase):
    """Tests for email metadata extraction."""

    @pytest.mark.django_db
    def test_prepare_metadata_default(self):
        """Test metadata preparation with no config."""
        metadata = _prepare_email_metadata(None, None, None)

        assert metadata['sender_email'] == 'info@larpmanager.com'
        assert metadata['sender_name'] == 'LarpManager'
        assert metadata['headers']['List-Unsubscribe'] == '<mailto:info@larpmanager.com>'
        assert metadata['bcc_recipients'] == []

    @pytest.mark.django_db
    def test_prepare_metadata_with_reply_to(self):
        """Test metadata preparation with reply-to header."""
        metadata = _prepare_email_metadata(None, None, MailHeaders(reply_to='reply@example.com'))

        assert metadata['headers']['Reply-To'] == 'reply@example.com'
        assert metadata['headers']['List-Unsubscribe'] == '<mailto:info@larpmanager.com>'

    @pytest.mark.django_db
    def test_prepare_metadata_with_association(self):
        """Test metadata preparation with association config."""
        association = self.create_association(slug='testassoc', name='Test Association')

        metadata = _prepare_email_metadata(association.id, None, None)

        # Should use association subdomain
        assert metadata['sender_email'] == 'testassoc@larpmanager.com'
        assert metadata['sender_name'] == 'Test Association'
        assert 'testassoc@larpmanager.com' in metadata['headers']['List-Unsubscribe']

    @pytest.mark.django_db
    def test_prepare_metadata_with_association_bcc(self):
        """Test metadata includes BCC when association has mail_cc enabled."""
        association = self.create_association(slug='testassoc', main_mail='admin@testassoc.com')
        AssociationConfig.objects.create(association=association, name="mail_cc", value="True")

        metadata = _prepare_email_metadata(association.id, None, None)

        assert 'admin@testassoc.com' in metadata['bcc_recipients']

    @pytest.mark.django_db
    def test_prepare_metadata_stores_org_main_mail(self):
        """Test metadata stores organization main_mail for SES backend."""
        association = self.create_association(slug='testassoc', name='Test Org', main_mail='contact@testassoc.com')

        metadata = _prepare_email_metadata(association.id, None, None)

        # Should store org_main_mail in metadata (for SES to use)
        assert metadata.get('org_main_mail') == 'contact@testassoc.com'
        # Should NOT have Reply-To in headers yet (SES will add it)
        assert 'Reply-To' not in metadata['headers']

    @pytest.mark.django_db
    def test_prepare_metadata_custom_reply_to_in_headers(self):
        """Test custom reply_to is added to headers."""
        association = self.create_association(slug='testassoc', main_mail='contact@testassoc.com')

        metadata = _prepare_email_metadata(association.id, None, MailHeaders(reply_to='custom@example.com'))

        # Custom reply_to should be in headers
        assert metadata['headers']['Reply-To'] == 'custom@example.com'

    @pytest.mark.django_db
    def test_prepare_metadata_event_overrides_association(self):
        """Test event metadata overrides association metadata."""
        association = self.get_association()
        run = self.get_run()

        # Mock event config to return SMTP user
        with patch('larpmanager.utils.larpmanager.tasks.get_event_config') as mock_get_config:
            mock_get_config.return_value = 'event@example.com'

            metadata = _prepare_email_metadata(association.id, run.id, None)

            # Should use event sender, not association
            assert metadata['sender_email'] == 'event@example.com'
            assert metadata['sender_name'] == run.event.name


class TestEmailMessageBuilding:
    """Tests for email message construction."""

    @pytest.mark.parametrize(
        "name",
        [
            "S\u00fcdandryll",
            "\u0395\u03bb\u03bb\u03ac\u03b4\u03b1",
            "Su\u0308dandryll",
            # Long enough to be folded by the default header encoding
            "Associazione Culturale di Gioco di Ruolo dal Vivo Citt\u00e0 Perdute",
            "\u0395\u03bb\u03bb\u03b7\u03bd\u03b9\u03ba\u03ae \u039b\u03ad\u03c3\u03c7\u03b7 \u03a0\u03b1\u03b9\u03c7\u03bd\u03b9\u03b4\u03b9\u03ce\u03bd \u03a1\u03cc\u03bb\u03c9\u03bd",
            "\u00dc" * 100,
        ],
    )
    def test_build_email_message_preserves_unicode_sender(self, name):
        metadata = {
            "sender_email": "from@example.com",
            "sender_name": name,
            "headers": {},
            "bcc_recipients": [],
        }

        message = _build_email_message(subj="Test", body="Test", m_email="to@example.com", metadata=metadata)
        sender, address = parseaddr(message.message()["From"])

        assert str(make_header(decode_header(sender))) == name
        assert address == "from@example.com"
        assert message.from_email.isascii()
        assert "\n" not in message.from_email
        assert message.message().as_bytes()

    def test_build_email_message_cleans_header_breaks(self):
        metadata = {
            "sender_email": "from@example.com",
            "sender_name": "Name\r\nBcc: other@example.com",
            "headers": {},
            "bcc_recipients": [],
        }

        message = _build_email_message(subj="Test", body="Test", m_email="to@example.com", metadata=metadata)

        assert "\r" not in message.from_email
        assert "\n" not in message.from_email
        assert message.message()["Bcc"] is None

    def test_build_email_message_with_internationalized_sender_domain(self):
        metadata = {
            "sender_email": "from@b\u00fccher.example",
            "sender_name": "S\u00fcdandryll",
            "headers": {},
            "bcc_recipients": [],
        }

        message = _build_email_message(subj="Test", body="Test", m_email="to@example.com", metadata=metadata)
        sender, address = parseaddr(message.message()["From"])

        assert str(make_header(decode_header(sender))) == "S\u00fcdandryll"
        assert address == "from@xn--bcher-kva.example"

    def test_build_email_message_basic(self):
        """Test building basic email message."""
        metadata = {
            'sender_email': 'from@example.com',
            'sender_name': 'Test Sender',
            'headers': {'Reply-To': 'reply@example.com'},
            'bcc_recipients': [],
        }

        message = _build_email_message(
            subj='Test Subject', body='<p>Test HTML</p>', m_email='to@example.com', metadata=metadata
        )

        assert message.subject == 'Test Subject'
        assert message.to == ['to@example.com']
        assert 'from@example.com' in message.from_email
        assert 'Test Sender' in message.from_email
        assert message.extra_headers['Reply-To'] == 'reply@example.com'
        assert len(message.alternatives) == 1  # HTML alternative

    def test_build_email_message_with_bcc(self):
        """Test building email message with BCC recipients."""
        metadata = {
            'sender_email': 'from@example.com',
            'sender_name': 'Test Sender',
            'headers': {},
            'bcc_recipients': ['bcc1@example.com', 'bcc2@example.com'],
        }

        message = _build_email_message(subj='Test', body='<p>Test</p>', m_email='to@example.com', metadata=metadata)

        assert message.bcc == ['bcc1@example.com', 'bcc2@example.com']

    def test_build_email_message_multipart(self):
        """Test email message has both plain text and HTML versions."""
        metadata = {
            'sender_email': 'from@example.com',
            'sender_name': 'Test',
            'headers': {},
            'bcc_recipients': [],
        }

        html_body = '<p>This is <strong>HTML</strong> content</p>'
        message = _build_email_message(subj='Test', body=html_body, m_email='to@example.com', metadata=metadata)

        # Check plain text body (should have HTML tags removed)
        assert '<p>' not in message.body
        assert '<strong>' not in message.body

        # Check HTML alternative exists
        assert len(message.alternatives) == 1
        assert message.alternatives[0][1] == 'text/html'
        assert html_body in message.alternatives[0][0]

    def test_build_email_message_with_org_main_mail(self):
        """Test email message stores org_main_mail attribute for SES."""
        metadata = {
            'sender_email': 'from@example.com',
            'sender_name': 'Test',
            'headers': {},
            'bcc_recipients': [],
            'org_main_mail': 'org@example.com',
        }

        message = _build_email_message(subj='Test', body='<p>Test</p>', m_email='to@example.com', metadata=metadata)

        # Check org_main_mail attribute is stored
        assert hasattr(message, 'org_main_mail')
        assert message.org_main_mail == 'org@example.com'

    def test_build_email_message_without_org_main_mail(self):
        """Test email message without org_main_mail doesn't have attribute."""
        metadata = {
            'sender_email': 'from@example.com',
            'sender_name': 'Test',
            'headers': {},
            'bcc_recipients': [],
        }

        message = _build_email_message(subj='Test', body='<p>Test</p>', m_email='to@example.com', metadata=metadata)

        # Check org_main_mail attribute is not set
        assert not hasattr(message, 'org_main_mail')


class TestMySendSimpleMail(BaseTestCase):
    """Integration tests for my_send_simple_mail function."""

    @pytest.mark.django_db
    def test_send_simple_mail_with_default_backend(self):
        """Test sending email with default backend."""
        with patch.object(EmailConnectionFactory, 'get_backend') as mock_get_backend:
            mock_backend = Mock()
            mock_get_backend.return_value = mock_backend

            my_send_simple_mail(
                subj='Test Subject', body='<p>Test Body</p>', m_email='test@example.com', association_id=None, run_id=None
            )

            # Verify backend was retrieved and send was called
            mock_get_backend.assert_called_once_with(None, None)
            mock_backend.send_message.assert_called_once()

            # Verify message properties
            sent_message = mock_backend.send_message.call_args[0][0]
            assert sent_message.subject == 'Test Subject'
            assert sent_message.to == ['test@example.com']

    @pytest.mark.django_db
    def test_send_simple_mail_with_ses_backend(self):
        """Test sending email via SES backend."""
        with patch.object(EmailConnectionFactory, 'get_backend') as mock_get_backend:
            mock_backend = Mock(spec=SESEmailBackend)
            mock_get_backend.return_value = mock_backend

            my_send_simple_mail(subj='Test', body='<p>Test</p>', m_email='test@example.com')

            # Verify SES backend was used
            mock_backend.send_message.assert_called_once()

    @pytest.mark.django_db
    def test_send_simple_mail_custom_smtp_priority(self):
        """Test custom SMTP takes priority over SES."""
        association = self.create_association()

        # Mock factory to return SMTP backend
        with patch.object(EmailConnectionFactory, 'get_backend') as mock_get_backend:
            mock_smtp_backend = Mock(spec=SMTPEmailBackend)
            mock_get_backend.return_value = mock_smtp_backend

            my_send_simple_mail(
                subj='Test', body='<p>Test</p>', m_email='test@example.com', association_id=association.id
            )

            # Verify backend was called with association_id
            mock_get_backend.assert_called_once_with(association.id, None)
            mock_smtp_backend.send_message.assert_called_once()

    @pytest.mark.django_db
    def test_send_simple_mail_with_reply_to(self):
        """Test email includes Reply-To header."""
        with patch.object(EmailConnectionFactory, 'get_backend') as mock_get_backend:
            mock_backend = Mock()
            mock_get_backend.return_value = mock_backend

            my_send_simple_mail(
                subj='Test', body='<p>Test</p>', m_email='test@example.com', headers=MailHeaders(reply_to='reply@example.com')
            )

            # Verify message has Reply-To header
            sent_message = mock_backend.send_message.call_args[0][0]
            assert sent_message.extra_headers['Reply-To'] == 'reply@example.com'

    @pytest.mark.django_db
    def test_send_simple_mail_ses_adds_org_reply_to(self):
        """Test SES backend adds org main_mail as Reply-To."""
        association = self.create_association(slug='testorg', main_mail='contact@testorg.com')

        with patch.object(EmailConnectionFactory, 'get_backend') as mock_get_backend:
            mock_ses_backend = Mock(spec=SESEmailBackend)
            mock_get_backend.return_value = mock_ses_backend

            my_send_simple_mail(
                subj='Test', body='<p>Test</p>', m_email='test@example.com', association_id=association.id
            )

            # Verify message has org_main_mail attribute
            sent_message = mock_ses_backend.send_message.call_args[0][0]
            assert hasattr(sent_message, 'org_main_mail')
            assert sent_message.org_main_mail == 'contact@testorg.com'

    @pytest.mark.django_db
    def test_send_simple_mail_ses_custom_reply_to_overrides(self):
        """Test custom Reply-To overrides org main_mail even with SES."""
        association = self.create_association(slug='testorg', main_mail='contact@testorg.com')

        with patch.object(EmailConnectionFactory, 'get_backend') as mock_get_backend:
            mock_ses_backend = Mock(spec=SESEmailBackend)
            mock_get_backend.return_value = mock_ses_backend

            my_send_simple_mail(
                subj='Test',
                body='<p>Test</p>',
                m_email='test@example.com',
                association_id=association.id,
                headers=MailHeaders(reply_to='custom@example.com'),
            )

            # Verify custom Reply-To is in headers (SES won't override it)
            sent_message = mock_ses_backend.send_message.call_args[0][0]
            assert sent_message.extra_headers['Reply-To'] == 'custom@example.com'

    @pytest.mark.django_db
    def test_send_simple_mail_error_handling(self):
        """Test error handling in send_simple_mail."""
        with patch.object(EmailConnectionFactory, 'get_backend') as mock_get_backend:
            # Mock backend that raises exception
            mock_backend = Mock()
            mock_backend.send_message.side_effect = Exception('SMTP Error')
            mock_get_backend.return_value = mock_backend

            # Mock mail_error function
            with patch('larpmanager.utils.larpmanager.tasks.mail_error') as mock_mail_error:
                with pytest.raises(Exception, match='SMTP Error'):
                    my_send_simple_mail(subj='Test', body='<p>Test</p>', m_email='test@example.com')

                # Verify error handler was called
                mock_mail_error.assert_called_once()


class TestBackendSelection(BaseTestCase):
    """Integration tests for backend selection logic."""

    @pytest.mark.django_db
    def test_backend_selection_priority_order(self):
        """Test backend selection follows priority order."""
        association = self.get_association()
        run = self.get_run()

        # Test with event SMTP configured
        with patch('larpmanager.mail.factory._get_event_smtp_config') as mock_event:
            with patch('larpmanager.mail.factory._get_association_smtp_config') as mock_assoc:
                with patch('larpmanager.mail.factory._is_ses_configured') as mock_ses:
                    mock_event.return_value = {'host': 'event.smtp.com'}
                    mock_assoc.return_value = {'host': 'assoc.smtp.com'}
                    mock_ses.return_value = True

                    backend = EmailConnectionFactory.get_backend(association.id, run.id)

                    # Should select event SMTP (highest priority)
                    assert isinstance(backend, SMTPEmailBackend)

        # Test with only association SMTP configured
        with patch('larpmanager.mail.factory._get_event_smtp_config') as mock_event:
            with patch('larpmanager.mail.factory._get_association_smtp_config') as mock_assoc:
                with patch('larpmanager.mail.factory._is_ses_configured') as mock_ses:
                    mock_event.return_value = None
                    mock_assoc.return_value = {'host': 'assoc.smtp.com'}
                    mock_ses.return_value = True

                    backend = EmailConnectionFactory.get_backend(association.id, run.id)

                    # Should select association SMTP
                    assert isinstance(backend, SMTPEmailBackend)

        # Test with only SES configured
        with patch('larpmanager.mail.factory._get_event_smtp_config') as mock_event:
            with patch('larpmanager.mail.factory._get_association_smtp_config') as mock_assoc:
                with patch('larpmanager.mail.factory._is_ses_configured') as mock_ses:
                    mock_event.return_value = None
                    mock_assoc.return_value = None
                    mock_ses.return_value = True

                    with patch('larpmanager.mail.factory.SESEmailBackend') as mock_ses_backend:
                        backend = EmailConnectionFactory.get_backend(association.id, run.id)

                        # Should create SES backend
                        mock_ses_backend.assert_called_once()


class TestDeletedRunMail(BaseTestCase):
    """Tests that mails tied to a deleted run are not sent."""

    @pytest.mark.django_db
    def test_queued_mail_of_deleted_run_is_skipped(self):
        """A mail queued for a deleted run (e.g. by the deletion cascade) is flagged and never sent."""
        run = self.get_run()
        run.delete()
        content = EmailContent.objects.create(run=run, subj='Subject', body='Body')
        recipient = EmailRecipient.objects.create(email_content=content, recipient='player@example.com')

        with patch('larpmanager.utils.larpmanager.tasks.my_send_simple_mail') as mock_send:
            my_send_mail_bkg.task_function(recipient.pk)
            mock_send.assert_not_called()

        recipient.refresh_from_db()
        assert recipient.skipped == 'run_deleted'
        assert recipient.sent is None

    @pytest.mark.django_db
    def test_bulk_mail_of_deleted_run_is_not_queued(self):
        """A broadcast scheduled before its run was deleted queues nothing."""
        run = self.get_run()
        run_id = run.id
        run.delete()

        with patch('larpmanager.utils.larpmanager.tasks.my_send_mail_bkg') as mock_bkg:
            send_mail_exec.task_function('player@example.com', 'Subject', 'Body', run_id=run_id)
            mock_bkg.assert_not_called()

        assert not EmailContent.objects.filter(subj__contains='Subject').exists()
