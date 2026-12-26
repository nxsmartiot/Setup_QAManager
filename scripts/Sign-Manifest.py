"""Sign a reviewed manifest locally, never distribute the private key."""
import argparse, base64, getpass, json, sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"backend"))
from cryptography.hazmat.primitives.serialization import load_pem_private_key,Encoding,PublicFormat
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from nexa_qa.installer_packages import validate_manifest
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument("manifest",type=Path);parser.add_argument("private_key",type=Path)
parser.add_argument("--key-id",required=True);parser.add_argument("--output",required=True,type=Path)
args=parser.parse_args()
raw=args.private_key.read_bytes()
try:key=load_pem_private_key(raw,password=None)
except TypeError:key=load_pem_private_key(raw,password=getpass.getpass("Signing key passphrase: ").encode())
if not isinstance(key,Ed25519PrivateKey):raise SystemExit("An Ed25519 signing key is required")
m=validate_manifest(json.loads(args.manifest.read_text(encoding="utf-8")))
canonical=json.dumps(m,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode("utf-8")
with args.output.open("x",encoding="utf-8") as f:
    json.dump({"key_id":args.key_id,"signature":base64.b64encode(key.sign(canonical)).decode()},f,indent=2)
print("Public trust entry (not a private key):",json.dumps({args.key_id:base64.b64encode(key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)).decode()}))
