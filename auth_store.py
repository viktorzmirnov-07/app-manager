"""Local password and session storage; no plaintext passwords are retained."""
import contextlib
import hashlib
import hmac
from pathlib import Path
from app_config import DATA, internal_key
import secrets
import sqlite3
import time

COOKIE = 'hub_session'
SESSION_SECONDS = 12 * 60 * 60

class AuthStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS failures(address TEXT PRIMARY KEY,count INTEGER,until REAL);
            ''')

    @contextlib.contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def digest(password, salt):
        return hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 600_000).hex()

    def initialize(self, reset=False):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not reset and db.execute("SELECT 1 FROM settings WHERE key='password'").fetchone():
                return None
            password = secrets.token_urlsafe(18)
            salt = secrets.token_hex(32)
            db.executemany('INSERT OR REPLACE INTO settings VALUES(?,?)', [
                ('salt',salt), ('password',self.digest(password,salt)), ('must_change','1')])
            db.execute('DELETE FROM sessions')
            return password

    def verify(self, password):
        if not isinstance(password,str) or len(password)>256:
            return False
        with self.db() as db:
            settings = dict(db.execute('SELECT key,value FROM settings'))
        return bool(settings.get('password')) and hmac.compare_digest(
            self.digest(password,settings['salt']),settings['password'])

    def blocked(self, address):
        with self.db() as db:
            row = db.execute('SELECT count,until FROM failures WHERE address=?',(address,)).fetchone()
        return bool(row and row[0]>=8 and row[1]>time.time())

    def failure(self, address):
        with self.db() as db:
            now = time.time()
            db.execute('DELETE FROM failures WHERE until<?',(now,))
            db.execute('INSERT INTO failures VALUES(?,1,?) ON CONFLICT(address) DO UPDATE SET count=count+1',
                       (address,now+15*60))

    def session(self, address=None):
        token = secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute('DELETE FROM sessions WHERE expires<?',(time.time(),))
            db.execute('INSERT INTO sessions VALUES(?,?)',(hashlib.sha256(token.encode()).hexdigest(),time.time()+SESSION_SECONDS))
            if address is not None:
                db.execute('DELETE FROM failures WHERE address=?',(address,))
        return token

    def valid(self, token):
        if not token or len(token)>128:
            return False
        with self.db() as db:
            return bool(db.execute('SELECT 1 FROM sessions WHERE token=? AND expires>?',
                        (hashlib.sha256(token.encode()).hexdigest(),time.time())).fetchone())

    def revoke(self, token):
        with self.db() as db:
            db.execute('DELETE FROM sessions WHERE token=?',(hashlib.sha256((token or '').encode()).hexdigest(),))

    def must_change(self):
        with self.db() as db:
            row = db.execute("SELECT value FROM settings WHERE key='must_change'").fetchone()
        return not row or row[0]=='1'

    def change(self, old, new):
        if not self.verify(old):
            raise ValueError('Current password is incorrect.')
        if not isinstance(new,str) or not 12<=len(new)<=256:
            raise ValueError('Use a password between 12 and 256 characters.')
        if new==old:
            raise ValueError('Choose a different password.')
        salt = secrets.token_hex(32)
        with self.db() as db:
            db.executemany('INSERT OR REPLACE INTO settings VALUES(?,?)',[
                ('salt',salt),('password',self.digest(new,salt)),('must_change','0')])
            db.execute('DELETE FROM sessions')

if __name__ == '__main__':
    import sys
    internal_key()
    store = AuthStore(DATA/'auth.sqlite')
    password = store.initialize(reset='--reset' in sys.argv)
    print(password if password else 'Password already configured; it was not changed.')
