from __future__ import annotations

import email as pyemail
from email.message import EmailMessage
from types import SimpleNamespace

from config import load_settings
from memory.contacts import ContactStore
from tools.email_tools import EmailHub


class FakeIMAP:
    def __init__(self, messages):
        self.messages = messages
        self.selected = None
        self._logged_out = False

    def login(self, user, pwd):
        return ('OK', [b'logged in'])

    def select(self, folder, readonly=False):
        self.selected = folder
        return ('OK', [b'1'])

    def search(self, charset, criteria):
        # return all ids
        ids = b' '.join([str(k).encode() for k in sorted(self.messages.keys())])
        return ('OK', [ids])

    def fetch(self, msg_id, what):
        mid = int(msg_id.decode() if isinstance(msg_id, (bytes, bytearray)) else msg_id)
        msg = self.messages.get(mid)
        if not msg:
            return ('NO', [None])
        raw = msg.as_bytes()
        if 'HEADER' in str(what):
            # return header-only bytes
            hdr = EmailMessage()
            for k in ['From','To','Subject','Date']:
                if msg.get(k):
                    hdr[k] = msg[k]
            return ('OK', [(b'1 (RFC822.HEADER {x}', hdr.as_bytes())])
        return ('OK', [(b'1 (RFC822 {x}', raw)])

    def store(self, msg_id, op, flags):
        return ('OK', [b''])

    def copy(self, msg_id, folder):
        return ('NO', [b'nope'])

    def expunge(self):
        return ('OK', [b''])

    def logout(self):
        self._logged_out = True
        return ('OK', [b'bye'])


def _make_msg(i, frm, subj, body='hello body', unread=True):
    m = EmailMessage()
    m['From'] = frm
    m['To'] = 'me@example.com'
    m['Subject'] = subj
    m['Date'] = 'Mon, 1 Jan 2026 10:00:00 +0000'
    m.set_content(body)
    return m


def test_contact_store_crud_and_resolution(tmp_path):
    db = tmp_path / 'ultron.db'
    cs = ContactStore(db)
    c = cs.add_contact(name='Rahul Sharma', aliases='rahul,r', email='rahul@example.com', phone_e164='+15550001111', instagram_handle='@rahul_ig', is_vip=True)
    assert c['id'] > 0 and c['is_vip'] is True

    got = cs.get_contact(c['id'])
    assert got['email'] == 'rahul@example.com'
    assert got['instagram_handle'] == 'rahul_ig'

    found = cs.find_contact('rah')
    assert found and found[0]['name'] == 'Rahul Sharma'

    res = cs.resolve_recipient('Rahul', channel='email')
    assert res['address'] == 'rahul@example.com'
    assert res['contact']['name'] == 'Rahul Sharma'

    res2 = cs.resolve_recipient('@rahul_ig', channel='instagram')
    assert res2['address'] == 'rahul_ig'

    res3 = cs.resolve_recipient('someone@other.com', channel='email')
    assert res3['match'] == 'raw' and res3['address'] == 'someone@other.com'

    upd = cs.update_contact(c['id'], notes='college friend', is_vip=False)
    assert upd['notes'] == 'college friend'
    assert upd['is_vip'] is False

    assert cs.delete_contact(c['id']) is True
    assert cs.get_contact(c['id']) is None


def test_email_hub_graceful_disable(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('IMAP_HOST', '')
    monkeypatch.setenv('IMAP_USER', '')
    monkeypatch.setenv('IMAP_PASSWORD', '')
    monkeypatch.setenv('SMTP_HOST', '')
    monkeypatch.setenv('SMTP_USER', '')
    monkeypatch.setenv('SMTP_PASSWORD', '')
    s = load_settings()
    s.imap_host = ''
    s.imap_user = ''
    s.imap_password = ''
    hub = EmailHub(s, contacts=None, bus=None)
    r = hub.list_emails()
    assert r['ok'] is False
    assert 'not configured' in r['error'].lower()


def test_email_hub_list_search_read_summarize_with_mock_imap(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('IMAP_HOST', 'imap.example.com')
    monkeypatch.setenv('IMAP_USER', 'me@example.com')
    monkeypatch.setenv('IMAP_PASSWORD', 'pw')
    monkeypatch.setenv('SMTP_HOST', '')
    s = load_settings()
    cs = ContactStore(tmp_path / 'ultron.db')
    cs.add_contact(name='VIP Boss', aliases='boss', email='boss@company.com', is_vip=True)
    hub = EmailHub(s, contacts=cs, bus=None)

    msgs = {
        1: _make_msg(1, 'Boss <boss@company.com>', 'Quarterly report', 'Please review'),
        2: _make_msg(2, 'Friend <friend@example.com>', 'Lunch', 'Want lunch?'),
    }
    monkeypatch.setattr(hub, '_imap_connect', lambda: FakeIMAP(msgs))

    lst = hub.list_emails(unread_only=False, limit=10)
    assert lst['ok'] is True
    assert lst['count'] == 2
    # VIP flagged
    boss = [e for e in lst['emails'] if e['from_email'] == 'boss@company.com'][0]
    assert boss['vip'] is True
    assert lst['artifact']['kind'] == 'email_inbox'

    sr = hub.search_emails('Lunch')
    assert sr['ok'] is True
    assert any(e['subject'] == 'Lunch' for e in sr['emails'])

    rd = hub.read_email('1')
    assert rd['ok'] is True
    assert 'Please review' in rd['email']['body']
    assert rd['email']['from_email'] == 'boss@company.com'

    summ = hub.summarize_inbox(unread_only=False, limit=10)
    assert summ['ok'] is True
    assert summ['vip_count'] == 1
    assert summ['artifact']['kind'] == 'email_digest'


def test_email_send_and_reply_dry_run_and_contact_resolution(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('SMTP_HOST', 'smtp.example.com')
    monkeypatch.setenv('SMTP_PORT', '587')
    monkeypatch.setenv('SMTP_USER', 'me@example.com')
    monkeypatch.setenv('SMTP_PASSWORD', 'pw')
    monkeypatch.setenv('SMTP_FROM', 'me@example.com')
    monkeypatch.setenv('IMAP_HOST', 'imap.example.com')
    monkeypatch.setenv('IMAP_USER', 'me@example.com')
    monkeypatch.setenv('IMAP_PASSWORD', 'pw')
    monkeypatch.setenv('COMMS_DRY_RUN', 'true')
    s = load_settings()
    cs = ContactStore(tmp_path / 'ultron.db')
    cs.add_contact(name='Rahul', email='rahul@example.com')
    hub = EmailHub(s, contacts=cs, bus=None)

    sent = hub.send_email('Rahul', 'Hi', 'Body')
    assert sent['ok'] is True
    assert sent['dry_run'] is True
    assert sent['preview']['to'] == 'rahul@example.com'

    # reply uses IMAP read then dry-run SMTP
    msgs = {1: _make_msg(1, 'Rahul <rahul@example.com>', 'Question', 'Original body')}
    monkeypatch.setattr(hub, '_imap_connect', lambda: FakeIMAP(msgs))
    rep = hub.reply_to_email('1', 'Thanks!')
    assert rep['ok'] is True
    assert rep['dry_run'] is True
    assert rep['preview']['to'] == 'rahul@example.com'
    assert rep['preview']['subject'].startswith('Re:')
    assert rep['preview']['body'] == 'Thanks!'


def test_archive_mark_dry_run(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('IMAP_HOST', 'imap.example.com')
    monkeypatch.setenv('IMAP_USER', 'me@example.com')
    monkeypatch.setenv('IMAP_PASSWORD', 'pw')
    monkeypatch.setenv('COMMS_DRY_RUN', 'true')
    s = load_settings()
    hub = EmailHub(s, contacts=None, bus=None)
    r = hub.archive_or_mark_email('123', 'mark_read')
    assert r['ok'] is True and r['dry_run'] is True
