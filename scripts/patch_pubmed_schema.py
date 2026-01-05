from lib.psql import execute

def main():
    print("Patching pubmed.ts_pubmed_articles...")
    try:
        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS abstract VARCHAR NOT NULL DEFAULT ''")
        print("✅ Successfully added 'abstract' column.")

        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS journal VARCHAR")
        print("✅ Successfully added 'journal' column.")

        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS authors_json JSONB")
        print("✅ Successfully added 'authors_json' column.")

        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS article_authors JSONB")
        print("✅ Successfully added 'article_authors' column.")

        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS isbn VARCHAR")
        print("✅ Successfully added 'isbn' column.")

        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS pub_year INTEGER")
        print("✅ Successfully added 'pub_year' column.")

        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS language VARCHAR")
        print("✅ Successfully added 'language' column.")

        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS country VARCHAR")
        print("✅ Successfully added 'country' column.")

        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS pub_type VARCHAR[]")
        print("✅ Successfully added 'pub_type' column.")

        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS mesh_headings JSONB")
        print("✅ Successfully added 'mesh_headings' column.")

        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS chemicals JSONB")
        print("✅ Successfully added 'chemicals' column.")

        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS article_ids_json JSONB")
        print("✅ Successfully added 'article_ids_json' column.")

        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS keywords VARCHAR[]")
        print("✅ Successfully added 'keywords' column.")

        # Note: dates_json and subjects_json might already exist or need adding. Adding for safety.
        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS dates_json JSONB")
        print("✅ Successfully added 'dates_json' column.")

        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS subjects_json JSONB")
        print("✅ Successfully added 'subjects_json' column.")

        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS history_json JSONB")
        print("✅ Successfully added 'history_json' column.")

        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS funding_map JSONB")
        print("✅ Successfully added 'funding_map' column.")

        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS permissions_json JSONB")
        print("✅ Successfully added 'permissions_json' column.")

        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS raw_record_xml TEXT")
        print("✅ Successfully added 'raw_record_xml' column.")

        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS journal_id INTEGER")
        print("✅ Successfully added 'journal_id' column.")

    except Exception as e:
        print(f"❌ Failed to patch table: {e}")

if __name__ == "__main__":
    main()
