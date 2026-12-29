from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError
import os
from datetime import datetime, timedelta, timezone
import jwt
from dotenv import load_dotenv

# OWASP-recommended Argon2id parameters (19 MiB, t=2, p=1). The
# library defaults (64 MiB, t=3, p=4) cost several seconds per verify
# on Render's throttled free-tier CPU and made every sign-in feel
# broken; these are the parameters OWASP lists as equivalent
# protection for interactive logins. Existing hashes made with the
# old parameters still verify (the parameters travel inside the
# hash string) and are transparently upgraded on next login -- see
# needs_rehash() and the login endpoint.
ph = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)

# A real Argon2 hash of a random-looking string, verified against when
# a login email does not exist so response timing does not reveal
# which emails are registered. Not a credential; matches nothing.
DUMMY_HASH = ph.hash("sharekart-dummy-password-for-timing")

def hash_password(password: str) -> str:
    return ph.hash(password)

def verify_password(password: str, hashed: str) -> bool:
    try:
        return ph.verify(hashed, password)
    except (VerifyMismatchError, InvalidHashError):
        return False

def needs_rehash(hashed: str) -> bool:
    """True when a stored hash uses older/weaker parameters than the
    current ones, so login can upgrade it after a successful verify
    (the only moment the plaintext password is available)."""
    try:
        return ph.check_needs_rehash(hashed)
    except InvalidHashError:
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
