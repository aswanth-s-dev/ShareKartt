from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
import os
from datetime import datetime, timedelta, timezone
import jwt
from dotenv import load_dotenv

ph = PasswordHasher()

def hash_password(password: str) -> str:
    return ph.hash(password)

def verify_password(password: str, hashed: str) -> bool:
    try:
        return ph.verify(hashed, password)
    except VerifyMismatchError:
        return False
load_dotenv()
SECRET_KEY = os.getenv("SECRET_KEY")
if not SECRET_KEY:
    # The key that signs login tokens (JWTs) must come from the
    # environment, never from code: anyone who can read the repo could
    # otherwise forge a token for any user. Generate one with:
    #   python -c "import secrets; print(secrets.token_hex(32))"
    # Locally put it in backend/.env; on Render set it in the API
    # service's Environment tab. Changing it logs everyone out.
    raise RuntimeError(
        "SECRET_KEY is not set. Generate one with "
        "'python -c \"import secrets; print(secrets.token_hex(32))\"' and set "
        "it in backend/.env (local) or the Render Environment tab (production)."
    )
ALGORITHM = "HS256"
ACCESS_TOKEN_MINUTES = 60

def create_access_token(user_id: int) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_MINUTES)
    payload = {"sub": str(user_id), "exp": expire}
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)
