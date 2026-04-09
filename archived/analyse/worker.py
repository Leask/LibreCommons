from archived.dataset import init
import sys

TOP_COUNT = 30

def analyse_medpub(ds, ds_mesh):
    article_count = ds.query(f'SELECT COUNT(*) FROM {ds.get_table_name()}')[0]['count']
    print(f"📃 Total articles: {article_count}")
    analyzed_rate = ds.query(f'SELECT COUNT(id) FROM {ds.get_table_name()} WHERE article_ids_flat IS NOT NULL')[0]['count'] / article_count
    print(f"📃 Analyzed rate: {analyzed_rate * 100 :.2f}%")
    uploaded_count = ds.query(f"SELECT COUNT(id) FROM {ds.get_table_name()} WHERE origin_storage_id_txt != '' OR origin_storage_id_pdf != '' OR origin_storage_id_tar != ''")[0]['count']
    print(f"📃 Total uploaded: {uploaded_count}")
    txt_count = ds.query(f"SELECT COUNT(id) FROM {ds.get_table_name()} WHERE origin_storage_id_txt != ''")[0]['count']
    pdf_count = ds.query(f"SELECT COUNT(id) FROM {ds.get_table_name()} WHERE origin_storage_id_pdf != ''")[0]['count']
    tar_count = ds.query(f"SELECT COUNT(id) FROM {ds.get_table_name()} WHERE origin_storage_id_tar != ''")[0]['count']
    print(f"📃 Total TXT  : {txt_count}")
    print(f"📃 Total PDF  : {pdf_count}")
    print(f"📃 Total JATS : {tar_count}")
    uploaded_rate = uploaded_count / article_count
    print(f"📃 Uploaded rate: {uploaded_rate * 100 :.2f}%")
    print('')
    journal_count = ds.query(f'SELECT COUNT(DISTINCT(journal)) FROM {ds.get_table_name()}')[0]['count']
    print(f"📰 Total journals: {journal_count}")
    journals = ds.query(f'SELECT journal, COUNT(id) FROM {ds.get_table_name()} GROUP BY journal ORDER BY COUNT(id) DESC LIMIT {TOP_COUNT}')
    print(f"📰 Top {TOP_COUNT} journals: {len(journals)}")
    for journal in journals:
        print(f'    => {journal["journal"]}: {journal["count"]}')
    print('')
    descriptor_count = ds_mesh.query(f'SELECT COUNT(DISTINCT(descriptorname)) FROM {ds_mesh.get_table_name()}')[0]['count']
    print(f"🔍 Total descriptors: {descriptor_count}")
    descriptors = ds_mesh.query(f'SELECT descriptorname, COUNT(id) FROM {ds_mesh.get_table_name()} GROUP BY descriptorname ORDER BY COUNT(id) DESC LIMIT {TOP_COUNT}')
    print(f"🔍 Top {TOP_COUNT} descriptors: {len(descriptors)}")
    for descriptor in descriptors:
        print(f'    => {descriptor["descriptorname"]}: {descriptor["count"]} (~ {descriptor["count"] / analyzed_rate :.0f})')
    print('')
    qualifier_count = ds_mesh.query(f'SELECT COUNT(DISTINCT(qualifiername)) FROM {ds_mesh.get_table_name()}')[0]['count']
    print(f"🔍 Total qualifiers: {qualifier_count}")
    qualifiers = ds_mesh.query(f'SELECT qualifiername, COUNT(id) FROM {ds_mesh.get_table_name()} GROUP BY qualifiername ORDER BY COUNT(id) DESC LIMIT {TOP_COUNT}')
    print(f"🔍 Top {TOP_COUNT} qualifiers: {len(qualifiers)}")
    for qualifier in qualifiers:
        print(f'    => {qualifier["qualifiername"]}: {qualifier["count"]} (~ {qualifier["count"] / analyzed_rate :.0f})')
    print('')
    pub_date = ds.query(f"SELECT pub_date, COUNT(id) FROM {ds.get_table_name()} GROUP BY pub_date ORDER BY COUNT(id) DESC LIMIT {TOP_COUNT}")
    print(f"📃 Top {TOP_COUNT} pub dates: {len(pub_date)}")
    for date in pub_date:
        print(f'    => {date["pub_date"] or "N/A"}: {date["count"]}')


def run(name):
    match name:
        case 'medpub':
            try:
                ds = init('medpub')
                ds_mesh = init('medpub_mesh_headings')
            except Exception as e:
                print(f"❌ Unable to init src-dataset: {name}. Error: {e}")
                sys.exit(1)
            return analyse_medpub(ds, ds_mesh)
        case _:
            raise ValueError(f'Unsupported dataset: {name}')


__all__ = [
    'run'
]
