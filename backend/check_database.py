"""Read-only database verification: python -m backend.check_database."""

import json
import os

import psycopg2


def main():
    with psycopg2.connect(
        host=os.environ.get("DB_HOST", "postgres"),
        port=os.environ.get("DB_PORT", "5432"),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        connect_timeout=5,
        options="-c default_transaction_read_only=on -c statement_timeout=10000",
    ) as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            extension = cursor.fetchone()
            cursor.execute("SELECT to_regclass('public.embeddings') IS NOT NULL")
            table_exists = cursor.fetchone()[0]
            result = {
                "reachable": True,
                "host": os.environ.get("DB_HOST", "postgres"),
                "port": int(os.environ.get("DB_PORT", "5432")),
                "pgvector_version": extension[0] if extension else None,
                "embeddings_table_exists": table_exists,
            }
            if table_exists and extension:
                cursor.execute("""
                    SELECT count(*),
                           count(*) FILTER (
                               WHERE btrim(text) <> ''
                                 AND embedding IS NOT NULL
                                 AND vector_dims(embedding) = 768
                           )
                    FROM public.embeddings
                """)
                total, usable = cursor.fetchone()
                result.update(embedding_rows=total, usable_embedding_rows=usable)
            print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
