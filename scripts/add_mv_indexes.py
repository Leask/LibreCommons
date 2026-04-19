"""Historical PubMed materialized-view index helper.

PubMed materialized views were removed during schema cleanup. The main PubMed
table now lives in the shared schema and uses PMCID as the primary key.
"""


def main() -> None:
    print('PubMed materialized views are no longer maintained.')


if __name__ == '__main__':
    main()
