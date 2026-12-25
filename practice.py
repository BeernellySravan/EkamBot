"""Local-only importer for the organizer's reviewed practice pack."""

import argparse
import os
from io import BytesIO
from zipfile import ZipFile

import psycopg
from dotenv import load_dotenv
from openpyxl import load_workbook
from psycopg import sql


def import_pack(path):
    load_dotenv()
    with ZipFile(path) as archive:
        ddl = archive.read("practice_schema.sql").decode("utf-8-sig")
        data = next(n for n in archive.namelist() if n.endswith("_practice_data.xlsx"))
        book = load_workbook(BytesIO(archive.read(data)), read_only=True, data_only=True)
    # Run only the supplied CREATE TABLE definitions against a fresh local database.
    statements = [s.strip() for s in ddl.split(";") if s.strip()]
    if not all(s.upper().startswith("CREATE TABLE ") for s in statements):
        raise ValueError("Check the practice schema before running this importer")
    with psycopg.connect(os.environ["ADMIN_URL"]) as db:
        if db.info.host not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("Use a local database")
        db.execute("SET LOCAL search_path = public")
        for statement in statements:
            db.execute(statement)
        tables = db.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='public'"
        ).fetchall()
        for (table,) in tables:
            if table not in book.sheetnames:
                raise ValueError("No sheet for " + table)
        counts = {}
        for sheet in book:
            if (sheet.title,) not in tables:
                continue
            rows = iter(sheet.values)
            header = next(rows)
            cols = sql.SQL(",").join(map(sql.Identifier, header))
            ident = sql.Identifier(sheet.title)
            statement = sql.SQL("COPY {} ({}) FROM STDIN").format(ident, cols)
            with db.cursor().copy(statement) as stream:
                for row in rows:
                    if any(v is not None for v in row):
                        stream.write_row(row)
            counts[sheet.title] = db.execute(
                sql.SQL("SELECT count(*) FROM {}").format(ident)
            ).fetchone()[0]
    book.close()
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pack")
    print(import_pack(parser.parse_args().pack))
