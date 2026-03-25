import os

from werkzeug.serving import run_simple

from app import create_app


app = create_app()


if __name__ == "__main__":
    run_simple(
        hostname="0.0.0.0",
        port=int(os.getenv("PORT", "5000")),
        application=app,
        use_debugger=False,
        use_reloader=False,
        threaded=True,
    )
