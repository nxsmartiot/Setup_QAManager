from __future__ import annotations
import hashlib, hmac, json, os, secrets, sqlite3, threading, time, uuid
from datetime import datetime, timezone
from pathlib import Path

def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")

def uid():
    return str(uuid.uuid4())

def dumps(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)

def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + ":" + hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1).hex()

class Store:
    def __init__(self, path:Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock=threading.RLock()
        self.db=sqlite3.connect(path,check_same_thread=False,timeout=20)
        self.db.row_factory=sqlite3.Row
        self.db.executescript("""
        PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS controllers(id TEXT PRIMARY KEY,serial TEXT UNIQUE COLLATE NOCASE NOT NULL,data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY,controller_id TEXT NOT NULL REFERENCES controllers(id),data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS users(username TEXT PRIMARY KEY COLLATE NOCASE,hash TEXT NOT NULL,role TEXT NOT NULL CHECK(role IN ('admin','engineer','viewer')));
        CREATE TABLE IF NOT EXISTS tokens(digest TEXT PRIMARY KEY,username TEXT NOT NULL REFERENCES users(username),expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS audit(seq INTEGER PRIMARY KEY AUTOINCREMENT,at TEXT NOT NULL,actor TEXT NOT NULL,action TEXT NOT NULL,target TEXT,detail TEXT);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS meter_profiles(id TEXT PRIMARY KEY,data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS installer_jobs(id TEXT PRIMARY KEY,data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS installer_profiles(id TEXT PRIMARY KEY,data TEXT NOT NULL);
        PRAGMA user_version=4;
        """)
        self.db.commit()
    def query(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql,args).fetchall()
    def execute(self,sql,args=()):
        with self.lock,self.db:
            return self.db.execute(sql,args).rowcount
    def audit(self,actor,action,target="",detail=""):
        self.execute("INSERT INTO audit(at,actor,action,target,detail) VALUES(?,?,?,?,?)",(now(),actor,action,target,str(detail)[:2000]))
    def list(self, table):
        assert table in ("controllers","sessions","meter_profiles","installer_jobs","installer_profiles")
        return [json.loads(r["data"]) for r in self.query(f"SELECT data FROM {table} ORDER BY rowid DESC")]
    def get(self,table, id):
        assert table in ("controllers","sessions","meter_profiles","installer_jobs","installer_profiles")
        rows=self.query(f"SELECT data FROM {table} WHERE id=?",(id,))
        return json.loads(rows[0]["data"]) if rows else None
    def controller(self, data):
        self.execute("INSERT INTO controllers(id,serial,data) VALUES(?,?,?)",(data["id"],data["serial"],dumps(data)))
    def save_session(self, data):
        self.execute("INSERT INTO sessions(id,controller_id,data) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",(data["id"],data["controller"]["id"],dumps(data)))
    def save_install_job(self,data):
        self.execute("INSERT INTO installer_jobs(id,data) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",(data["id"],dumps(data)))
    def save_install_profile(self,data):
        self.execute("INSERT INTO installer_profiles(id,data) VALUES(?,?)",(data["id"],dumps(data)))
    def replace_controller(self,data):
        self.execute("UPDATE controllers SET data=? WHERE id=? AND serial=?",(dumps(data),data["id"],data["serial"]))
    def settings(self):
        rows=self.query("SELECT data FROM settings WHERE key='global'")
        return json.loads(rows[0]["data"]) if rows else {"device_manager":{},"retention_days":365}
    def put_settings(self,data):
        self.execute("INSERT INTO settings(key,data) VALUES('global',?) ON CONFLICT(key) DO UPDATE SET data=excluded.data",(dumps(data),))
    def setup_needed(self):
        return not bool(self.query("SELECT 1 FROM users LIMIT 1"))
    def add_user(self,username,password,role, first=False):
        with self.lock,self.db:
            if first and not self.setup_needed(): raise ValueError("Setup already completed")
            self.db.execute("INSERT INTO users VALUES(?,?,?)",(username,password_hash(password),role))
    def login(self,username,password):
        rows=self.query("SELECT * FROM users WHERE username=?",(username,))
        hash_value=rows[0]["hash"] if rows else password_hash("invalid","0"*32)
        if not hmac.compare_digest(password_hash(password,hash_value.split(":")[0]),hash_value) or not rows:
            return None
        token=secrets.token_urlsafe(40)
        self.execute("DELETE FROM tokens WHERE expires<?",(time.time(),))
        self.execute("INSERT INTO tokens VALUES(?,?,?)",(hashlib.sha256(token.encode()).hexdigest(),rows[0]["username"],time.time()+12*3600))
        return dict(token=token,username=rows[0]["username"],role=rows[0]["role"])
    def user(self,token):
        rows=self.query("SELECT u.username,u.role FROM tokens t JOIN users u ON u.username=t.username WHERE digest=? AND expires>?",(hashlib.sha256(token.encode()).hexdigest(),time.time()))
        return dict(rows[0]) if rows else None
    def revoke(self,token):
        self.execute("DELETE FROM tokens WHERE digest=?",(hashlib.sha256(token.encode()).hexdigest(),))
    def close(self):
        self.db.close()


class InstanceLock:
    """One orchestrator per local work directory, with OS release on process exit."""
    def __init__(self,path):
        self.file=path.open("a+b")
        try:
            self.file.seek(0,2)
            if self.file.tell()==0:self.file.write(b"0");self.file.flush()
            self.file.seek(0)
            if os.name=="nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise RuntimeError("Another Nexa QA process already owns this data directory") from None
    def close(self):
        self.file.close()
