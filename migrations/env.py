import os
from pathlib import Path

from alembic import context
from sqlalchemy import create_engine

from agredat.storage import metadata

url_file = os.environ.get("AGREDAT_DATABASE_URL_FILE")
url = Path(url_file).read_text().strip() if url_file else os.environ["DATABASE_URL"]

if context.is_offline_mode():
    context.configure(url=url, target_metadata=metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(url)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=metadata)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()
