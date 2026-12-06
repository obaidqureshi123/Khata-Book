import os

from khata_app import create_app

app = create_app()

if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "5000"))
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"

    if os.environ.get("USE_WAITRESS", "0") == "1" and not debug:
        from waitress import serve

        serve(app, host=host, port=port, threads=4)
    else:
        app.run(host=host, port=port, debug=debug)
