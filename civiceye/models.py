"""Database models. All timestamps are stored as naive UTC and displayed in Asia/Kolkata."""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from .extensions import db


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


_ID_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I confusion


def new_public_id() -> str:
    """Opaque, non-sequential complaint identifier (~60 bits of randomness)."""
    return "CE-" + "".join(secrets.choice(_ID_ALPHABET) for _ in range(12))


class Role:
    CITIZEN = "citizen"
    REVIEWER = "reviewer"
    ADMIN = "admin"
    ALL = (CITIZEN, REVIEWER, ADMIN)


class User(UserMixin, db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(254), unique=True, nullable=False, index=True)
    display_name = db.Column(db.String(80), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default=Role.CITIZEN, index=True)
    is_active_account = db.Column(db.Boolean, nullable=False, default=True)
    is_demo = db.Column(db.Boolean, nullable=False, default=False)
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    department = db.relationship("Department")

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)  # scrypt by default in Werkzeug 3

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

    @property
    def is_active(self) -> bool:  # Flask-Login hook
        return self.is_active_account

    @property
    def is_staff(self) -> bool:
        return self.role in (Role.REVIEWER, Role.ADMIN)

    @property
    def is_admin(self) -> bool:
        return self.role == Role.ADMIN


class Department(db.Model):
    """Simulated project departments unless genuine municipal participation is arranged."""
    __tablename__ = "departments"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)
    is_simulated = db.Column(db.Boolean, nullable=False, default=True)


class CategoryDepartment(db.Model):
    __tablename__ = "category_departments"
    category = db.Column(db.String(30), primary_key=True)
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"), nullable=False)
    department = db.relationship("Department")


class Complaint(db.Model):
    __tablename__ = "complaints"
    id = db.Column(db.Integer, primary_key=True)
    public_id = db.Column(db.String(20), unique=True, nullable=False, index=True, default=new_public_id)
    reporter_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)

    description = db.Column(db.Text, nullable=False)
    landmark = db.Column(db.String(120))
    observed_at = db.Column(db.DateTime, nullable=False)
    latitude = db.Column(db.Float, nullable=False)
    longitude = db.Column(db.Float, nullable=False)
    location_source = db.Column(db.String(20), nullable=False, default="manual")  # geolocation|manual

    # Categories: AI suggestions live in InferenceRecord; these are human decisions.
    submitted_category = db.Column(db.String(30), nullable=False)
    reviewed_category = db.Column(db.String(30))

    status = db.Column(db.String(20), nullable=False, default="submitted", index=True)
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"), index=True)
    assigned_to_id = db.Column(db.Integer, db.ForeignKey("users.id"), index=True)

    # Priority inputs (None = unknown, distinct from a confirmed low value)
    reviewed_risk = db.Column(db.Integer)  # 1..5 human-reviewed safety risk
    location_sensitivity = db.Column(db.Integer)  # 0..2 reviewed context
    location_rationale = db.Column(db.String(255))
    priority_override = db.Column(db.Float)
    priority_override_reason = db.Column(db.String(255))

    resolution_note = db.Column(db.Text)
    resolved_at = db.Column(db.DateTime)

    consent_given_at = db.Column(db.DateTime, nullable=False)
    is_demo = db.Column(db.Boolean, nullable=False, default=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    reporter = db.relationship("User", foreign_keys=[reporter_id])
    assigned_to = db.relationship("User", foreign_keys=[assigned_to_id])
    department = db.relationship("Department")
    attachments = db.relationship("Attachment", back_populates="complaint", order_by="Attachment.id",
                                  cascade="all, delete-orphan")
    history = db.relationship("StatusEvent", back_populates="complaint", order_by="StatusEvent.created_at",
                              cascade="all, delete-orphan")
    inferences = db.relationship("InferenceRecord", back_populates="complaint", order_by="InferenceRecord.id",
                                 cascade="all, delete-orphan")

    @property
    def effective_category(self) -> str:
        return self.reviewed_category or self.submitted_category

    @property
    def primary_image(self):
        for a in self.attachments:
            if a.kind == "evidence":
                return a
        return None


class Attachment(db.Model):
    __tablename__ = "attachments"
    id = db.Column(db.Integer, primary_key=True)
    public_id = db.Column(db.String(32), unique=True, nullable=False, default=lambda: secrets.token_urlsafe(16))
    complaint_id = db.Column(db.Integer, db.ForeignKey("complaints.id"), nullable=False, index=True)
    uploaded_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    kind = db.Column(db.String(20), nullable=False, default="evidence")  # evidence|clarification|resolution
    stored_name = db.Column(db.String(80), nullable=False, unique=True)  # random name, never user-supplied
    mime_type = db.Column(db.String(40), nullable=False)
    width = db.Column(db.Integer)
    height = db.Column(db.Integer)
    size_bytes = db.Column(db.Integer)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    complaint = db.relationship("Complaint", back_populates="attachments")


class InferenceRecord(db.Model):
    """Original AI/rule output, kept separate from human decisions."""
    __tablename__ = "inference_records"
    id = db.Column(db.Integer, primary_key=True)
    complaint_id = db.Column(db.Integer, db.ForeignKey("complaints.id"), nullable=False, index=True)
    kind = db.Column(db.String(20), nullable=False)  # image|text
    method = db.Column(db.String(30), nullable=False)  # e.g. unavailable|rule_based_keywords|yolo
    model_id = db.Column(db.String(120))
    status = db.Column(db.String(20), nullable=False)  # ok|unavailable|error
    output_json = db.Column(db.JSON)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    complaint = db.relationship("Complaint", back_populates="inferences")


class StatusEvent(db.Model):
    """Audit trail of status changes and other complaint events."""
    __tablename__ = "status_events"
    id = db.Column(db.Integer, primary_key=True)
    complaint_id = db.Column(db.Integer, db.ForeignKey("complaints.id"), nullable=False, index=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    event_type = db.Column(db.String(30), nullable=False, default="status")  # status|category|risk|assignment|note|priority_override|reopen_request
    from_status = db.Column(db.String(20))
    to_status = db.Column(db.String(20))
    public_note = db.Column(db.Text)  # visible to the citizen
    internal_note = db.Column(db.Text)  # staff only
    details = db.Column(db.JSON)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)

    complaint = db.relationship("Complaint", back_populates="history")
    actor = db.relationship("User")


class Assignment(db.Model):
    __tablename__ = "assignments"
    id = db.Column(db.Integer, primary_key=True)
    complaint_id = db.Column(db.Integer, db.ForeignKey("complaints.id"), nullable=False, index=True)
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"))
    assignee_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    assigned_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)


class ReopenRequest(db.Model):
    __tablename__ = "reopen_requests"
    id = db.Column(db.Integer, primary_key=True)
    complaint_id = db.Column(db.Integer, db.ForeignKey("complaints.id"), nullable=False, index=True)
    requested_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    reason = db.Column(db.Text, nullable=False)
    state = db.Column(db.String(20), nullable=False, default="pending", index=True)  # pending|approved|declined
    decided_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    decision_note = db.Column(db.Text)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    decided_at = db.Column(db.DateTime)

    complaint = db.relationship("Complaint")
    requested_by = db.relationship("User", foreign_keys=[requested_by_id])


class Notification(db.Model):
    __tablename__ = "notifications"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    complaint_id = db.Column(db.Integer, db.ForeignKey("complaints.id"))
    message = db.Column(db.String(300), nullable=False)
    is_read = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)

    complaint = db.relationship("Complaint")


class Feedback(db.Model):
    __tablename__ = "feedback"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    rating = db.Column(db.Integer)  # 1..5 optional
    message = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    user = db.relationship("User")


class AuditEvent(db.Model):
    """System-level audit (logins, account changes, config changes, seeding)."""
    __tablename__ = "audit_events"
    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    action = db.Column(db.String(60), nullable=False, index=True)
    target = db.Column(db.String(120))
    details = db.Column(db.JSON)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)

    actor = db.relationship("User")


# ---------------------------------------------------------------------------
# Phase 2: Road network + road-condition reports
# ---------------------------------------------------------------------------

REPORT_TYPES = ("heavy_traffic", "blocked_lane", "full_block", "waterlogging", "pothole", "road_work")

# Default TTL per report type (minutes) and reconfirm extension (minutes)
REPORT_TTL_MIN = {
    "heavy_traffic": 45,
    "blocked_lane": 180,
    "full_block": 120,
    "waterlogging": 360,
    "road_work": 10080,      # 7 days
    "pothole": 43200,        # 30 days
}
REPORT_EXTEND_MIN = {
    "heavy_traffic": 30,
    "blocked_lane": 120,
    "full_block": 60,
    "waterlogging": 180,
    "road_work": 10080,
    "pothole": 43200,
}

# Penalty seconds added to edge cost per active report type
REPORT_PENALTY_SECONDS = {
    "heavy_traffic": 45,
    "blocked_lane": 90,
    "waterlogging": 120,
    "road_work": 60,
    "pothole": 15,
    "full_block": None,  # edge removed (infinite cost) instead of penalty
}

# Confirmations needed for a full_block to remove an edge
FULL_BLOCK_CONFIRMATIONS = 2

# Penalty (seconds added to a road segment) for reports with a reviewed risk 1..5.
# Design choices, not validated values. Large enough that a confirmed severe
# pothole makes the router take a short detour.
SEVERITY_PENALTY_SECONDS = {1: 30, 2: 60, 3: 120, 4: 200, 5: 300}
SEVERITY_TYPE_MULTIPLIER = {"pothole": 1.0, "waterlogging": 1.5}
# Only short-lived conditions fade with age; potholes/waterlogging last until expiry or resolution.
TRANSIENT_REPORT_TYPES = {"heavy_traffic", "blocked_lane"}
# Unverified quick reports (no reviewer, no second user confirming) count at half weight.
UNVERIFIED_WEIGHT = 0.5
# Complaint categories that are mirrored into road reports once a reviewer confirms them.
ROUTING_CATEGORIES = {"pothole": "pothole", "waterlogging": "waterlogging"}


class RoadSegment(db.Model):
    """A road segment from OSMnx, simplified to a single drivable edge."""
    __tablename__ = "road_segments"
    id = db.Column(db.Integer, primary_key=True)
    osm_way_id = db.Column(db.BigInteger, index=True)
    u_node = db.Column(db.BigInteger, nullable=False)   # OSM start node
    v_node = db.Column(db.BigInteger, nullable=False)   # OSM end node
    name = db.Column(db.String(120))
    highway = db.Column(db.String(40))                  # residential, tertiary, secondary, ...
    length_m = db.Column(db.Float, nullable=False)
    free_flow_kmph = db.Column(db.Float, nullable=False)
    geometry_geojson = db.Column(db.Text)               # LineString GeoJSON
    oneway = db.Column(db.Boolean, nullable=False, default=False)
    is_demo = db.Column(db.Boolean, nullable=False, default=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    reports = db.relationship("RoadReport", back_populates="segment", cascade="all, delete-orphan")
    observations = db.relationship("TrafficObservation", back_populates="segment", cascade="all, delete-orphan")


class RoadReport(db.Model):
    """A citizen-submitted road-condition report (instant, expires per type)."""
    __tablename__ = "road_reports"
    id = db.Column(db.Integer, primary_key=True)
    public_id = db.Column(db.String(20), unique=True, nullable=False, index=True, default=new_public_id)
    reporter_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    segment_id = db.Column(db.Integer, db.ForeignKey("road_segments.id"), nullable=True, index=True)
    type = db.Column(db.String(20), nullable=False, index=True)  # one of REPORT_TYPES
    latitude = db.Column(db.Float, nullable=False)
    longitude = db.Column(db.Float, nullable=False)
    description = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)
    expires_at = db.Column(db.DateTime, nullable=False, index=True)
    status = db.Column(db.String(20), nullable=False, default="active", index=True)  # active|expired|cleared
    confirm_count = db.Column(db.Integer, nullable=False, default=0)
    dismiss_count = db.Column(db.Integer, nullable=False, default=0)
    is_demo = db.Column(db.Boolean, nullable=False, default=False, index=True)
    complaint_id = db.Column(db.Integer, db.ForeignKey("complaints.id"), nullable=True)  # optional escalation
    # Set when the report mirrors a reviewer-confirmed complaint: reviewed risk 1..5
    # drives the routing penalty, and verified reports count at full weight.
    severity = db.Column(db.Integer, nullable=True)
    verified = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())

    reporter = db.relationship("User")
    segment = db.relationship("RoadSegment", back_populates="reports")
    confirmations = db.relationship("ReportConfirmation", back_populates="report", cascade="all, delete-orphan")
    complaint = db.relationship("Complaint")
    group_links = db.relationship(
        "ReportLink", back_populates="report", cascade="all, delete-orphan",
        foreign_keys="ReportLink.report_id"
    )

    @property
    def is_active(self) -> bool:
        from datetime import timezone
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        return self.status == "active" and self.expires_at > now

    @property
    def is_expired(self) -> bool:
        from datetime import timezone
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        return self.expires_at <= now


class ReportConfirmation(db.Model):
    """A confirm/dismiss vote on a road report."""
    __tablename__ = "report_confirmations"
    id = db.Column(db.Integer, primary_key=True)
    report_id = db.Column(db.Integer, db.ForeignKey("road_reports.id"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    vote = db.Column(db.String(10), nullable=False)  # confirm|dismiss
    at = db.Column(db.DateTime, nullable=False, default=utcnow)

    report = db.relationship("RoadReport", back_populates="confirmations")
    user = db.relationship("User")

    __table_args__ = (
        db.UniqueConstraint("report_id", "user_id", name="uq_report_confirmation_user"),
    )


class TrafficObservation(db.Model):
    """A timestamped congestion observation for a segment (append-only history)."""
    __tablename__ = "traffic_observations"
    id = db.Column(db.Integer, primary_key=True)
    segment_id = db.Column(db.Integer, db.ForeignKey("road_segments.id"), nullable=False, index=True)
    observed_at = db.Column(db.DateTime, nullable=False, index=True)
    period = db.Column(db.String(10), nullable=False)  # peak|offpeak
    pcu_per_min = db.Column(db.Float, nullable=False)
    stopped_ratio = db.Column(db.Float, nullable=False)
    level = db.Column(db.String(10), nullable=False, index=True)  # low|medium|high
    source = db.Column(db.String(20), nullable=False)  # video|manual|demo
    job_id = db.Column(db.Integer, nullable=True)      # FK to traffic_jobs when added
    threshold_version = db.Column(db.String(20))
    is_demo = db.Column(db.Boolean, nullable=False, default=False, index=True)

    segment = db.relationship("RoadSegment", back_populates="observations")


# ---------------------------------------------------------------------------
# Phase 3: Traffic video -> congestion
# ---------------------------------------------------------------------------

VIEWPOINT_PERIODS = ("peak", "offpeak")


class Viewpoint(db.Model):
    """A fixed camera viewpoint covering a road segment."""
    __tablename__ = "viewpoints"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    segment_id = db.Column(db.Integer, db.ForeignKey("road_segments.id"), nullable=True, index=True)
    latitude = db.Column(db.Float, nullable=False)
    longitude = db.Column(db.Float, nullable=False)
    roi_polygon_json = db.Column(db.Text, nullable=True)      # GeoJSON Polygon
    count_line_json = db.Column(db.Text, nullable=True)       # GeoJSON LineString
    direction_label = db.Column(db.String(40))                # e.g. "towards DSCE"
    is_demo = db.Column(db.Boolean, nullable=False, default=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    segment = db.relationship("RoadSegment")
    uploads = db.relationship("TrafficUpload", back_populates="viewpoint", cascade="all, delete-orphan")


class TrafficUpload(db.Model):
    """A recorded video clip uploaded for counting."""
    __tablename__ = "traffic_uploads"
    id = db.Column(db.Integer, primary_key=True)
    viewpoint_id = db.Column(db.Integer, db.ForeignKey("viewpoints.id"), nullable=False, index=True)
    stored_name = db.Column(db.String(120), nullable=False, unique=True)  # random name outside static/
    recorded_at = db.Column(db.DateTime, nullable=False)   # when the video was recorded
    period = db.Column(db.String(10), nullable=False)      # peak|offpeak
    duration_s = db.Column(db.Float, nullable=True)
    uploaded_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    uploaded_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    is_demo = db.Column(db.Boolean, nullable=False, default=False, index=True)

    viewpoint = db.relationship("Viewpoint", back_populates="uploads")
    uploaded_by = db.relationship("User")
    jobs = db.relationship("TrafficJob", back_populates="upload", cascade="all, delete-orphan")


class TrafficJob(db.Model):
    """A counting job queued for the traffic worker."""
    __tablename__ = "traffic_jobs"
    id = db.Column(db.Integer, primary_key=True)
    upload_id = db.Column(db.Integer, db.ForeignKey("traffic_uploads.id"), nullable=False, index=True)
    status = db.Column(db.String(20), nullable=False, default="queued", index=True)  # queued|running|done|failed
    model_name = db.Column(db.String(60))                  # e.g. "yolov8n"
    conf_threshold = db.Column(db.Float, default=0.25)
    frame_stride = db.Column(db.Integer, default=6)        # process every Nth frame (~5 fps at 30fps)
    started_at = db.Column(db.DateTime, nullable=True)
    finished_at = db.Column(db.DateTime, nullable=True)
    error = db.Column(db.Text, nullable=True)

    upload = db.relationship("TrafficUpload", back_populates="jobs")
    counts = db.relationship("TrafficCount", back_populates="job", cascade="all, delete-orphan")


class TrafficCount(db.Model):
    """Per-window vehicle counts produced by a job."""
    __tablename__ = "traffic_counts"
    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.Integer, db.ForeignKey("traffic_jobs.id"), nullable=False, index=True)
    window_start_s = db.Column(db.Float, nullable=False)   # seconds into the video
    window_len_s = db.Column(db.Float, nullable=False)     # window length in seconds
    per_class = db.Column(db.JSON, nullable=False)         # {"car": 4, "motorcycle": 2, ...}
    pcu = db.Column(db.Float, nullable=False)              # passenger car units
    stopped_ratio = db.Column(db.Float, nullable=False)    # fraction of tracks nearly stationary

    job = db.relationship("TrafficJob", back_populates="counts")


# PCU weights per vehicle class (per architecture.md)
PCU_WEIGHTS = {
    "motorcycle": 0.5,
    "car": 1.0,
    "auto": 0.8,
    "bus": 2.5,
    "truck": 2.5,
}

# Vehicle classes the detector reports (COCO mapping documented)
VEHICLE_CLASSES = ("car", "motorcycle", "bus", "truck", "auto")

VIEWPOINT_MAX_SNAP_M = 40  # a camera may stand back from the road, but not further than this

# Relative-density thresholds for ONE fixed viewpoint (project defaults, not validated;
# calibrate per viewpoint with manual counts). Labels mean relative density, not verified congestion.
DEFAULT_CONGESTION_THRESHOLDS = {
    "low_max": 20.0,       # PCU/min <= 20 -> low
    "high_min": 60.0,      # PCU/min >= 60 -> high
    "stopped_high": 0.5,   # stopped_ratio >= 0.5 -> high regardless of count
}


# ---------------------------------------------------------------------------
# Phase 2 extension: Duplicate linking / incident groups
# ---------------------------------------------------------------------------

class ReportGroup(db.Model):
    """Groups related road reports (duplicate reports of the same incident)."""
    __tablename__ = "report_groups"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=True)          # e.g. "Main Rd waterlogging"
    representative_report_id = db.Column(db.Integer, db.ForeignKey("road_reports.id"), nullable=True)
    segment_id = db.Column(db.Integer, db.ForeignKey("road_segments.id"), nullable=True, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    is_demo = db.Column(db.Boolean, nullable=False, default=False, index=True)

    representative = db.relationship("RoadReport", foreign_keys=[representative_report_id])
    segment = db.relationship("RoadSegment")
    links = db.relationship("ReportLink", back_populates="group", cascade="all, delete-orphan")


class ReportLink(db.Model):
    """Links a road report to a group (marks it as a duplicate/related report)."""
    __tablename__ = "report_links"
    id = db.Column(db.Integer, primary_key=True)
    group_id = db.Column(db.Integer, db.ForeignKey("report_groups.id"), nullable=False, index=True)
    report_id = db.Column(db.Integer, db.ForeignKey("road_reports.id"), nullable=False, index=True)
    linked_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    linked_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)

    group = db.relationship("ReportGroup", back_populates="links")
    report = db.relationship("RoadReport")
    linked_by = db.relationship("User")

    __table_args__ = (
        db.UniqueConstraint("group_id", "report_id", name="uq_report_group_report"),
    )
