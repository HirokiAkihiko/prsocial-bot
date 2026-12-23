import hashlib, hmac, sys
SECRET = "ganti-secret-ini-sebelum-jual"
device = sys.argv[1].strip().upper()
days = int(sys.argv[2]) if len(sys.argv) > 2 else 30
sig = hmac.new(SECRET.encode(), f"{device}-{days}".encode(), hashlib.sha256).hexdigest()[:10].upper()
print(f"{device}-{days}-{sig}")
