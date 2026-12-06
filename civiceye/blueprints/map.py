"""Public map page: road segments with congestion + citizen road-condition reports."""
from flask import Blueprint, render_template

from ..extensions import db
from ..models import RoadSegment

bp = Blueprint("map", __name__)


@bp.route("/map")
def index():
    is_demo = None  # template handles both auth/unauth via JS
    return render_template("public/map.html")


@bp.route("/navigate")
def navigate():
    return render_template("public/navigate.html")
