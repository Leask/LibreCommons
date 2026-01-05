from lib.psql import execute

def main():
    print("Reverting schema for pubmed.ts_pubmed_articles...")

    # Columns to drop based on user request "keep only these columns"
    columns_to_drop = [
        "abstract",
        "journal",
        "authors_json",
        "article_authors",
        "isbn",
        "pub_year",
        "language",
        "country",
        "pub_type",
        "mesh_headings",
        "chemicals",
        "article_ids_json",
        "history_json",
        "funding_map",
        "permissions_json",
        "raw_record_xml"
    ]

    for col in columns_to_drop:
        try:
            execute(f"ALTER TABLE pubmed.ts_pubmed_articles DROP COLUMN IF EXISTS {col}")
            print(f"✅ Successfully dropped '{col}' column.")
        except Exception as e:
            print(f"❌ Failed to drop '{col}' column: {e}")

if __name__ == "__main__":
    main()
