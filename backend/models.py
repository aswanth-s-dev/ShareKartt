from database import Base
from sqlalchemy import Boolean, Column, Float, Integer, String, Text, DateTime, ForeignKey, Numeric, UniqueConstraint, func
from sqlalchemy.orm import relationship

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    email = Column(String(255), unique=True, index=True, nullable=False)
    password_hash = Column(String(255), nullable=False)
    # Google's stable subject id, set on first Google sign-in. Matching
    # on this (not just email) stops a reassigned email inheriting an
    # account. Linking Google does not remove the password: like
    # regular websites, both sign-in methods then work.
    google_sub = Column(String(255), nullable=True)
    # Whether password_hash is a real password the user chose.
    # Google-created accounts store the hash of a random secret
    # nobody knows, so the hash alone cannot tell us; this flag can.
    # Register and POST /me/password set it; Google create clears it;
    # Google linking an existing account leaves it unchanged.
    has_password = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())



class Community(Base):
    __tablename__ = "communities"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(150), unique=True, nullable=False)
    kind = Column(String(50), nullable=False)
    description = Column(Text)
    join_mode = Column(String(20), default="open")
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class Post(Base):
    __tablename__ = "posts"

    id = Column(Integer, primary_key=True, index=True)
    author_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    community_id = Column(Integer, ForeignKey("communities.id"), nullable=True)
    kind = Column(String(20), nullable=False, default="offer")
    terms = Column(String(20))
    title = Column(String(150), nullable=False)
    description = Column(Text)
    price = Column(Numeric(10, 2))
    # Optional item photo, resized in the browser and stored as data
    # URLs (free-tier disk is ephemeral). image_thumb (~400px) rides
    # along in list payloads; image (~900px) is fetched on demand
    # from GET /posts/{id}/image so feeds stay light.
    image = Column(Text)
    image_thumb = Column(Text)
    status = Column(String(20), nullable=False, default="open")
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    author = relationship("User")

class CommunityMember(Base):
    __tablename__ = "community_members"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    community_id = Column(Integer, ForeignKey("communities.id"), nullable=False, index=True)
    role = Column(String(20), nullable=False, default="member")
    status = Column(String(20), nullable=False, default="active")
    joined_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "community_id", name="one_membership_per_community"),
    )

class BorrowRequest(Base):
    __tablename__ = "borrow_requests"

    id = Column(Integer, primary_key=True, index=True)
    post_id = Column(Integer, ForeignKey("posts.id"), nullable=False, index=True)
    requester_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    message = Column(Text)
    status = Column(String(20), nullable=False, default="pending")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    # Tracking: one timestamp per stage of the transaction, so the
    # tracking page can show a timeline. All start empty (NULL) and are
    # stamped by PATCH /requests/{id} as the request moves along.
    approved_at = Column(DateTime(timezone=True))     # owner approved
    handed_over_at = Column(DateTime(timezone=True))  # item changed hands
    due_at = Column(DateTime(timezone=True))          # lend/rent: return by this time
    returned_at = Column(DateTime(timezone=True))     # lend/rent: item came back
    completed_at = Column(DateTime(timezone=True))    # giveaway: handover finished it
    requested_duration_days = Column(Integer)         # lend/rent period the borrower proposed
    duration_days = Column(Integer)                   # lend/rent period agreed at approval
    pending_extension_days = Column(Integer)          # extension awaiting owner decision
    extension_requested_at = Column(DateTime(timezone=True))
    approved_extension_days = Column(Integer)         # total extension days the owner approved
                                                      # (trust score: extension honoured)
    total_price = Column(Numeric(12, 2))              # rent only: price x days, frozen at approval
    # (12 digits, not 10: max price 99,999,999.99 x 90 days needs them,
    # and Numeric(10,2) overflowed on Postgres at approval time)

    post = relationship("Post")
    requester = relationship("User")


class HelpOffer(Base):
    """Someone offering to help with a request post (kind="request")."""
    __tablename__ = "help_offers"

    id = Column(Integer, primary_key=True, index=True)
    post_id = Column(Integer, ForeignKey("posts.id"), nullable=False, index=True)
    helper_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    message = Column(Text)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("post_id", "helper_id", name="one_offer_per_helper"),
    )

    post = relationship("Post")
    helper = relationship("User")

class Message(Base):
    __tablename__ = "messages"

    id = Column(Integer, primary_key=True, index=True)
    request_id = Column(Integer, ForeignKey("borrow_requests.id"), nullable=False, index=True)
    sender_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    body = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    sender = relationship("User")


class OfferMessage(Base):
    """A chat message between the person who asked and a helper (one chat per help offer)."""
    __tablename__ = "offer_messages"

    id = Column(Integer, primary_key=True, index=True)
    offer_id = Column(Integer, ForeignKey("help_offers.id"), nullable=False, index=True)
    sender_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    body = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    sender = relationship("User")

class UserProfile(Base):
    __tablename__ = "user_profiles"

    user_id = Column(Integer, ForeignKey("users.id"), primary_key=True)
    bio = Column(Text)
    # Public location label: area/city text the user chooses to
    # show on their profile and item cards (e.g. "Naduvannur,
    # Kozhikode"). Free text, validated to <=80 chars on write;
    # escaped on render. Not coordinates -- see approx_lat/lng.
    location = Column(String(100))
    avatar = Column(Text)   # profile picture: small data URL (upload) or https URL (Google)
    # Opt-in approximate location for distance sorting. Only ever a
    # coarse (~1 km grid) point: the server rounds coordinates to
    # 2 decimal places before storing, and turning sharing off
    # deletes them. Exact device coordinates are never stored.
    share_location = Column(Boolean, default=False)
    approx_lat = Column(Float)
    approx_lng = Column(Float)
    location_updated_at = Column(DateTime(timezone=True))
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
