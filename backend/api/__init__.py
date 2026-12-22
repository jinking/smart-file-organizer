"""Local HTTP API for the fixed visual workbench (P4).

Same-origin loopback only: every request must carry a loopback Host header and
a loopback Origin (when present). All /api/v1 endpoints except session creation
require a valid local session cookie plus a matching CSRF header. The only
endpoint that can start an execution is POST /api/v1/plans/{id}/confirm-and-organize,
which is called by the fixed React confirmation button.
"""
