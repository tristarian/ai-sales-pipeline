"""The screens: FastAPI, Jinja2 templates and HTMX, served by uvicorn.

Every screen calls the Python APIs that already hold the rules (review queue, sequences, stage trigger, export);
this package adds sign-in, CSRF, roles and the HTML, and no second copy of any rule.
"""
