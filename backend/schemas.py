from pydantic import BaseModel, EmailStr, Field, ConfigDict, field_validator
from decimal import Decimal
from typing import Literal, Optional
from datetime import datetime

def _reject_bool(value):
    # JSON true/false is not a number, but Python bool is an int
    # subclass and pydantic's lax mode happily reads true as 1 --
    # duration_days=true approved a 1-day loan, price=true meant Rs 1.
    if isinstance(value, bool):
        raise ValueError("Must be a number, not true/false")
    return value

class UserCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("Name cannot be empty")
        return value
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)

class UserOut(BaseModel):
    id: int
    name: str
    email: EmailStr
    # Profile picture: a small data URL (uploaded) or an https URL
    # (from Google sign-in). Null means "show initials".
    avatar: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)


class RegisteredUserOut(UserOut):
    # Registering signs you straight in. The token mirrors login's:
    # browsers that block the cross-site session cookie (Safari)
    # fall back to sending it as a Bearer header.
    access_token: str
    token_type: str = "bearer"


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

class PasswordSet(BaseModel):
    # Set (or change) the password on your own signed-in account.
    # This is how a Google-created/linked account -- which has no
    # usable password -- gains manual email/password sign-in.
    password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(min_length=8, max_length=128)

class GoogleAuthRequest(BaseModel):
    # The ID token ("credential") Google Identity Services hands the
    # browser after the user picks an account. The server verifies it
    # with Google; the browser's copy of the claims is never trusted.
    credential: str = Field(min_length=1, max_length=4096)

class AuthConfigOut(BaseModel):
    # Public by design (it identifies the app to Google, it is not a
    # secret). Null = Google sign-in is not configured on this server,
    # so the frontend hides the button.
    google_client_id: Optional[str] = None

class AvatarUpdate(BaseModel):
    # A resized image as a data URL, or null to remove the photo.
    # The length cap is a first gate; main.py checks the decoded size
    # and the actual image bytes before storing anything.
    avatar: Optional[str] = Field(default=None, max_length=250000)

class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class PostCreate(BaseModel):
    title: str = Field(min_length=3, max_length=150)

    @field_validator("title")
    @classmethod
    def title_not_blank(cls, value):
        value = value.strip()
        if len(value) < 3:
            raise ValueError("Title must be at least 3 characters")
        return value
    description: Optional[str] = Field(default=None, max_length=2000)
    terms: Literal["lend", "rent", "giveaway"]
    price: Optional[Decimal] = Field(default=None, gt=0, le=Decimal('99999999.99'), decimal_places=2)

    @field_validator("price", mode="before")
    @classmethod
    def price_not_bool(cls, value):
        return _reject_bool(value)
    # Optional item photo, resized in the browser to two JPEG data
    # URLs: image_thumb (~400px, shown on cards) and image (~900px,
    # fetched only when the detail sheet opens). Both or neither;
    # main.py checks decoded size and image bytes before storing.
    image: Optional[str] = Field(default=None, max_length=600000)
    image_thumb: Optional[str] = Field(default=None, max_length=150000)


class PostOut(BaseModel):
    id: int
    kind: str
    title: str
    description: Optional[str]
    terms: Optional[str]
    price: Optional[float]
    status: str
    created_at: datetime
    author_name: str
    author_avatar: Optional[str] = None
    # Card-sized item photo (data URL) or null. The full-size image
    # is deliberately NOT in list payloads; see GET /posts/{id}/image.
    image_thumb: Optional[str] = None
    author_id: int = 0
    community_id: Optional[int] = None
    is_mine: bool = False        # did the logged-in user write this post?
    offer_count: int = 0         # how many people offered help (requests)
    i_offered: bool = False      # have I already offered help? (requests)
    i_requested: bool = False    # do I already have an open borrow request? (offers)
    # Approximate distance to the owner, only when the caller gave
    # a location (sort=nearest) and the owner opted in to sharing
    # theirs. Null otherwise; never derived from exact coordinates.
    distance_km: Optional[float] = None
    # Owner's public, user-chosen location label (e.g.
    # "Naduvannur, Kozhikode"), like a marketplace seller
    # location. Plain text the owner typed; null if not set.
    author_location_label: Optional[str] = None
    # Owner's trust score, derived from completed transactions
    # (see trust_for_users in main.py). Level is the badge label:
    # "New member" / "Trusted" / "Highly trusted" /
    # "Community pillar".
    author_trust_points: int = 0
    author_trust_level: str = "New member"

class PostImageOut(BaseModel):
    # Full-size item photo (data URL), fetched only when the detail
    # sheet opens so list payloads stay light. Null = no photo.
    image: Optional[str] = None

class CommunityCreate(BaseModel):
    name: str = Field(min_length=3, max_length=150)

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, value):
        value = value.strip()
        if len(value) < 3:
            raise ValueError("Name must be at least 3 characters")
        return value
    kind: Literal["college", "hostel", "department", "club", "neighborhood"]
    description: Optional[str] = Field(default=None, max_length=1000)
    join_mode: Literal["open", "approval"] = "open"

class CommunityOut(BaseModel):
    id: int
    name: str
    kind: str
    description: Optional[str]
    join_mode: str
    member_count: int
    my_status: Optional[str]
    my_role: Optional[str]


class CommunityPostCreate(BaseModel):
    title: str = Field(min_length=3, max_length=150)

    @field_validator("title")
    @classmethod
    def title_not_blank(cls, value):
        value = value.strip()
        if len(value) < 3:
            raise ValueError("Title must be at least 3 characters")
        return value
    description: Optional[str] = Field(default=None, max_length=2000)
    kind: Literal["offer", "request"]
    terms: Optional[Literal["lend", "rent", "giveaway"]] = None
    price: Optional[Decimal] = Field(default=None, gt=0, le=Decimal('99999999.99'), decimal_places=2)

    @field_validator("price", mode="before")
    @classmethod
    def price_not_bool(cls, value):
        return _reject_bool(value)
    image: Optional[str] = Field(default=None, max_length=600000)
    image_thumb: Optional[str] = Field(default=None, max_length=150000)


class RequestDecision(BaseModel):
    action: Literal["approve", "decline"]

class BorrowRequestCreate(BaseModel):
    message: Optional[str] = Field(default=None, max_length=500)
    # Borrower proposes the period (lend/rent); owner may counter at
    # approval. Optional for older clients / giveaways.
    requested_duration_days: Optional[int] = Field(default=None, ge=1, le=90)

    @field_validator("requested_duration_days", mode="before")
    @classmethod
    def requested_duration_not_bool(cls, value):
        return _reject_bool(value)

class BorrowAction(BaseModel):
    action: Literal["approve", "decline", "handover", "return", "cancel",
                    "request_extension", "approve_extension",
                    "decline_extension", "cancel_extension",
                    "mark_returned", "confirm_return"]
    # Only used by "approve" for lend/rent: final agreed days (owner
    # may counter the borrower's proposal). Optional: server falls
    # back to the requested days, then a default.
    duration_days: Optional[int] = Field(default=None, ge=1, le=90)
    # Only used by "request_extension": extra days asked for.
    extension_days: Optional[int] = Field(default=None, ge=1, le=90)

    @field_validator("duration_days", "extension_days", mode="before")
    @classmethod
    def days_not_bool(cls, value):
        return _reject_bool(value)

class BorrowRequestOut(BaseModel):
    id: int
    post_id: int
    post_title: str
    post_image_thumb: Optional[str] = None   # small item photo for the card
    terms: Optional[str]
    status: str
    message: Optional[str]
    other_id: int   # so Messages can link to their profile
    other_name: str
    other_avatar: Optional[str] = None
    i_am_owner: bool
    created_at: datetime
    # Tracking fields (null until that stage happens)
    approved_at: Optional[datetime] = None
    handed_over_at: Optional[datetime] = None
    due_at: Optional[datetime] = None
    returned_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    requested_duration_days: Optional[int] = None
    duration_days: Optional[int] = None
    pending_extension_days: Optional[int] = None
    extension_requested_at: Optional[datetime] = None
    total_price: Optional[float] = None
    is_overdue: bool = False   # computed: active and past its due date
    # Latest chat message, for the conversation list preview/sort
    last_message: Optional[str] = None
    last_message_at: Optional[datetime] = None
    last_message_mine: bool = False


class HelpOfferCreate(BaseModel):
    message: Optional[str] = Field(default=None, max_length=500)

class HelpOfferOut(BaseModel):
    id: int
    post_id: int
    helper_name: str
    helper_avatar: Optional[str] = None
    message: Optional[str]
    created_at: datetime

class MessageCreate(BaseModel):
    body: str = Field(min_length=1, max_length=1000)

class MessageOut(BaseModel):
    id: int
    body: str
    sender_name: str
    mine: bool
    created_at: datetime


class OfferThreadOut(BaseModel):
    id: int
    post_id: int
    post_title: str
    other_id: int   # so Messages can link to their profile
    other_name: str
    other_avatar: Optional[str] = None
    i_am_asker: bool
    message: Optional[str]
    created_at: datetime
    last_message: Optional[str] = None
    last_message_at: Optional[datetime] = None
    last_message_mine: bool = False


class ProfileUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    bio: Optional[str] = Field(default=None, max_length=300)
    # Public location label shown on the profile and item cards
    # (area/city text the user chooses, OLX-style). `location`
    # is the original field name; `location_label` is the same
    # thing under its clearer name -- either may be sent.
    location: Optional[str] = Field(default=None, max_length=80)
    location_label: Optional[str] = Field(default=None, max_length=80)

class ProfileOut(BaseModel):
    id: int
    name: str
    avatar: Optional[str] = None
    bio: Optional[str]
    location: Optional[str]
    # Same value as `location`, named for what it is: the
    # public area/city label the user chose to show.
    location_label: Optional[str] = None
    # Approximate distance from the viewer, only on someone
    # else's profile when both opted into distance sharing.
    # Null otherwise.
    distance_km: Optional[float] = None
    member_since: datetime
    is_me: bool
    email: Optional[str] = None      # only filled in on your own profile
    # True only on your own profile when the account is linked to
    # Google, so the UI can explain password sign-in / offer to
    # set a password. Never revealed about other users.
    uses_google: bool = False
    # True only on your own profile when a usable password is set,
    # so the UI can say "set a password" vs "change password".
    has_password: bool = False
    posts_count: int
    lent_count: int
    borrowed_count: int
    # Trust score derived from completed transactions (never a
    # stored counter). on_time_rate is the % of this user's
    # completed lend/rent borrowings returned by the due date,
    # or null when they have not borrowed yet.
    trust_points: int = 0
    trust_level: str = "New member"
    completed_count: int = 0
    on_time_rate: Optional[int] = None
    # Location sharing state. approx_* is the coarse (~1 km
    # grid) point: present on your own profile, and on someone
    # else's only when they opted into sharing (it powers the
    # approximate-area mini map on their profile). Exact
    # coordinates are never stored, so never returned.
    share_location: bool = False
    approx_lat: Optional[float] = None
    approx_lng: Optional[float] = None
    location_updated_at: Optional[datetime] = None

class LocationUpdate(BaseModel):
    # share=False deletes any stored coordinates. share=True needs
    # lat/lng; the server coarsens them to a ~1 km grid before
    # storing, so exact coordinates never reach the database.
    share: bool
    lat: Optional[float] = Field(default=None, ge=-90, le=90)
    lng: Optional[float] = Field(default=None, ge=-180, le=180)

    @field_validator("lat", "lng", mode="before")
    @classmethod
    def coords_not_bool(cls, value):
        return _reject_bool(value)


class LocationOut(BaseModel):
    share_location: bool = False
    approx_lat: Optional[float] = None
    approx_lng: Optional[float] = None
    location_updated_at: Optional[datetime] = None


class NearbyItemOut(BaseModel):
    id: int
    title: str
    terms: Optional[str]
    price: Optional[float]
    image_thumb: Optional[str] = None


class NearbyUserOut(BaseModel):
    user_id: int
    name: str
    avatar: Optional[str] = None
    location_label: Optional[str] = None
    # Coarse (~1 km grid) point the user opted in to sharing, and
    # the approximate distance from the caller's coarse point.
    approx_lat: float
    approx_lng: float
    distance_km: float
    open_item_count: int
    items: list[NearbyItemOut] = []


class MemberOut(BaseModel):
    user_id: int
    name: str
    avatar: Optional[str] = None
    role: str
    joined_at: datetime
    is_me: bool