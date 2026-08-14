"""sackcount backend — AI-based sack detection, counting & video analysis.

Layout per TDD §3: api/ (REST+WS+MJPEG) · core/ (settings, logging, time, db,
redis) · models/ (SQLAlchemy) · schemas/ (Pydantic) · services/ (session
manager, alerting, retention, corrections, recovery) · vision/ (stream,
detector, tracker, geometry, counting FSM, overlay, pipeline, workers).
"""
