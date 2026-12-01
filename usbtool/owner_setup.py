# SPDX-License-Identifier: GPL-3.0-only
"""Create an Owner only over a direct USB link, then use the pinned HTTPS session."""
import hashlib
import http.client
import json
import unicodedata
import uuid

from . import edge

USB_HOST = '10.55.0.2'
USB_CLIENT = '10.55.0.1'
_JS_WHITESPACE = '\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff'


def _valid_text(value, minimum, maximum):
    return minimum <= len(value.encode('utf-16-le')) // 2 <= maximum and not any(
        ord(char) < 32 or ord(char) == 127 for char in value)


def password_key(device_public_hex, username, password):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    account = unicodedata.normalize('NFC', username).strip(_JS_WHITESPACE).lower()
    password = unicodedata.normalize('NFC', password)
    if not _valid_text(account, 1, 32) or not _valid_text(password, 8, 64):
        raise edge.EdgeError('用户名需为 1–32 个字符，密码需为 8–64 个字符。')
    salt = f'RustSimHub.Password.v1\0{device_public_hex}\0{account}'.encode('utf-8')
    seed = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, 210000, dklen=32)
    return Ed25519PrivateKey.from_private_bytes(seed)


class USBSetup:
    def post(self, command):
        if command.get('op') not in ('identity', 'setup_challenge', 'setup_finish') or 'setup_code' in command:
            raise edge.EdgeError('USB 首次设置不支持该操作。')
        request_id = str(uuid.uuid4())
        body = json.dumps({'protocol': 2, 'id': request_id, 'command': command}).encode()
        connection = http.client.HTTPConnection(USB_HOST, 80, timeout=19, source_address=(USB_CLIENT, 0))
        finishing = command['op'] == 'setup_finish'
        try:
            connection.connect()
        except OSError as error:
            connection.close()
            raise edge.EdgeError('无法连接 USB 首次设置入口。请确认棒子已正常启动、USB 网卡已连接。') from error
        try:
            connection.request('POST', '/api/v2', body, {
                'Origin': f'http://{USB_HOST}',
                'Content-Type': 'application/json',
                'X-RustSimHub-Request': '2',
            })
            response = connection.getresponse()
            raw = response.read(edge.MAX_RESPONSE + 1)
        except (OSError, http.client.HTTPException) as error:
            if finishing:
                raise edge.Uncertain('创建回执未确认，请先用刚才的账号密码登录核对。') from error
            raise edge.EdgeError('未能读取 USB 设置响应。') from error
        finally:
            connection.close()
        if finishing and response.status >= 500:
            raise edge.Uncertain('创建回执未确认，请先用刚才的账号密码登录核对。')
        if response.status != 200 or len(raw) > edge.MAX_RESPONSE:
            raise edge.CoreRefused(f'设备拒绝 USB 首次设置请求（HTTP {response.status}）。')
        try:
            reply = json.loads(raw)
            result = reply['result']
            if reply['protocol'] != 2 or reply['id'] != request_id or not isinstance(result, dict):
                raise ValueError
        except (KeyError, TypeError, ValueError) as error:
            if finishing:
                raise edge.Uncertain('创建回执不匹配，请先用刚才的账号密码登录核对。') from error
            raise edge.EdgeError('USB 设置回执不匹配。') from error
        if 'error' in result:
            raise edge.CoreRefused('设备拒绝创建管理员，请确认这台棒子尚未创建管理员。')
        return result


def open_owner_session(transport, pin, username, password, create=False, usb=None):
    if transport.host != USB_HOST:
        raise edge.EdgeError('管理员配网需使用 USB 地址 10.55.0.2:8443。')
    if edge.identity(transport) != pin:
        raise edge.PinMismatch('设备公钥与已核对的 USB 棒子不匹配。')
    session = edge.Session(transport, pin, password_key(pin, username, password))
    if create:
        usb = usb or USBSetup()
        identity = usb.post({'op': 'identity'})
        if edge._bytes(identity.get('public_key'), 32).hex() != pin:
            raise edge.PinMismatch('USB 设置入口的设备公钥与管理后台不一致。')
        if identity.get('owner_setup_available') is not True:
            raise edge.CoreRefused('设备已有管理员，请直接用管理员密码登录。')
        challenge = usb.post({'op': 'setup_challenge', 'public_key': list(session.public)})
        proof = edge.prove(challenge, session.device_key, session.public, session.key.sign,
                           'bootstrap', expected_kind='owner')
        result = usb.post({'op': 'setup_finish', 'challenge_id': challenge['id'], 'signature': proof})
        if result.get('owner_initialized') is not True:
            raise edge.Uncertain('创建回执未确认，请先用刚才的账号密码登录核对。')
    session.login(expected_kind='owner')
    return session
