c3queue
-------

``c3queue`` is a small Python web app, generating the page at
https://c3queue.de. It displays the (historical and current) waiting time at
the ticket queue at Chaos Communication Congress.

``c3queue`` integrates with postix_. If you want to use it with your postix
installation, you'll have to empty the ``c3queue.csv`` file, and choose a
secret passphrase. Enter the passphrase in your postix configuration, and also
set it as environment variable ``C3QUEUE_SECRET`` when starting the c3queue server.

Other than that, install the requirements and run the server using just_
(you'll need Python 3.9+)::

   just install --extra prod  # Install dependencies
   just run                   # Run development server at :8001
   just server                # Run production server with gunicorn

Or run manually with any of the methods in the aiohttp docs_, for example with gunicorn::

   uv run gunicorn --bind unix:/run/gunicorn/c3queue --worker-class aiohttp.GunicornWebWorker src.c3queue:main

``c3queue`` expects to receive POST requests on the ``/pong`` endpoint in the
format::

    HTTP POST /pong
    Authorization: thesecrettoken

    ping=2018-12-26+16%3A30%3A25&pong=2018-12-26+16%3A33%3A02

The timestamp format is only loosely defined. Everything that the ``dateutil``
library can parse by default will be understood.

If the event has several entrances, send the name of the entrance as an
additional, optional ``location`` field::

    ping=2026-12-27T10%3A30%3A25%2B00%3A00&pong=2026-12-27T10%3A33%3A02%2B00%3A00&location=Mitte

We only show waiting times on Day 0 and Day 1.

Run the tests with ``just test``.


.. _postix: https://github.com/c3cashdesk/postix
.. _just: https://github.com/casey/just
.. _docs: https://aiohttp.readthedocs.io/en/stable/deployment.html
