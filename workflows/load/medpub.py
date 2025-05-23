from concurrent.futures import ThreadPoolExecutor
from curses.ascii import EOT
from datetime import datetime
from lib import logger
from lib.psql import query, batch_insert
from psycopg.types.json import Jsonb
from tqdm import tqdm
from typing import List, Dict, Any
import glob
import json
import math
import os
import xml.etree.ElementTree as ET

ds = None
BATCH_SIZE = 100

def get_text(elem, path, default=None):
    found = elem.find(path)
    return found.text if found is not None else default

def get_all_texts(elem, path):
    return [e.text for e in elem.findall(path) if e.text]

def insert_records_batch(records):
    ids = [r[0] for r in records]
    res = query(
        f"SELECT id FROM {ds.get_table_name()} WHERE id in ({','.join(ids)})"
    )
    if len(ids) == len(res):
        logger.info(
            f"Skipping {len(ids)} items records that already exist in the database")
        return
    insert_query = f"""
    INSERT INTO {ds.get_table_name()} (id, title, abstract, journal, authors,
    isbn, pub_date, language, country, publication_types, mesh_headings,
    chemicals, article_ids)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (id) DO NOTHING
    """
    logger.info(f'🔥 Inserting {len(records)} records')
    return batch_insert(insert_query, records)

def parse_pubmed_article(article_elem: ET.Element) -> Dict[str, Any]:
    pmid = get_text(article_elem, './MedlineCitation/PMID')
    article_title = get_text(article_elem, './MedlineCitation/Article/ArticleTitle')
    abstract = get_text(article_elem, './MedlineCitation/Article/Abstract/AbstractText')
    journal = get_text(article_elem, './MedlineCitation/Article/Journal/Title')
    issn = get_text(article_elem, './MedlineCitation/Article/Journal/ISSN')
    pub_date = get_text(article_elem, './MedlineCitation/Article/Journal/JournalIssue/PubDate/MedlineDate')
    language = get_text(article_elem, './MedlineCitation/Article/Language')
    country = get_text(article_elem, './MedlineCitation/MedlineJournalInfo/Country')
    publication_types = get_all_texts(article_elem, './MedlineCitation/Article/PublicationTypeList/PublicationType')
    # AuthorList
    author_list_elem = article_elem.find('./MedlineCitation/Article/AuthorList')
    author_names = []
    if author_list_elem is not None:
        for author in author_list_elem.findall('Author'):
            last = get_text(author, 'LastName')
            fore = get_text(author, 'ForeName')
            affiliation_info = author.find('AffiliationInfo')
            affiliation = get_text(affiliation_info, 'Affiliation') if affiliation_info is not None else None
            if fore and last:
                name = f'{fore} {last}'
            elif last:
                name = last
            elif fore:
                name = fore
            else:
                name = ''
            if name:
                if affiliation:
                    author_names.append(f'{name} ({affiliation})')
                else:
                    author_names.append(name)
            elif affiliation:
                author_names.append(affiliation)
    # MeshHeadingList
    mesh_list_elem = article_elem.find('./MedlineCitation/MeshHeadingList')
    mesh_list = []
    if mesh_list_elem is not None:
        for mesh in mesh_list_elem.findall('MeshHeading'):
            descriptor = mesh.find('DescriptorName')
            qualifiers = mesh.findall('QualifierName')
            mesh_list.append({
                'DescriptorName': descriptor.text if descriptor is not None else None,
                'DescriptorUI': descriptor.attrib.get('UI') if descriptor is not None else None,
                'MajorTopicYN': descriptor.attrib.get('MajorTopicYN') if descriptor is not None else None,
                'Qualifiers': [
                    {
                        'QualifierName': q.text,
                        'QualifierUI': q.attrib.get('UI'),
                        'MajorTopicYN': q.attrib.get('MajorTopicYN')
                    } for q in qualifiers
                ]
            })
    # ChemicalList
    chemical_list_elem = article_elem.find('./MedlineCitation/ChemicalList')
    chemical_list = []
    if chemical_list_elem is not None:
        for chem in chemical_list_elem.findall('Chemical'):
            chemical_list.append({
                'RegistryNumber': get_text(chem, 'RegistryNumber'),
                'NameOfSubstance': get_text(chem, 'NameOfSubstance'),
                'SubstanceUI': chem.find('NameOfSubstance').attrib.get('UI') if chem.find('NameOfSubstance') is not None else None
            })
    # ArticleIdList
    article_id_list_elem = article_elem.find('./PubmedData/ArticleIdList')
    article_id_list = []
    if article_id_list_elem is not None:
        for aid in article_id_list_elem.findall('ArticleId'):
            article_id_list.append({
                'IdType': aid.attrib.get('IdType'),
                'Value': aid.text
            })
    # Merge Result
    # result = {
    #     'id': pmid,
    #     'title': article_title,
    #     'abstract': abstract,
    #     'journal': journal,
    #     'authors': author_names,
    #     'issn': issn,
    #     'pub_date': pub_date,
    #     'language': language,
    #     'country': country,
    #     'publication_types': publication_types,
    #     'mesh_headings': mesh_list,
    #     'chemicals': chemical_list,
    #     'article_ids': article_id_list,
    # }
    result = [
        pmid, article_title or '', abstract or '', journal or '',
        Jsonb(author_names or []), issn or '', pub_date or '', language or '',
        country or '', Jsonb(publication_types or []), Jsonb(mesh_list or []),
        Jsonb(chemical_list or []), Jsonb(article_id_list or []),
    ]
    # Preview
    logger.info(f'🌟 PMID: {pmid}')
    # logger.info(f'--- Article PMID: {pmid} ---')
    # logger.info(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def parse_xml_file(xml_path: str) -> List[Dict[str, Any]]:
    tree = ET.parse(xml_path)
    root = tree.getroot()
    articles = []
    total_processed = 0
    for article_elem in root.findall('PubmedArticle'):
        articles.append(parse_pubmed_article(article_elem))
        if len(articles) >= BATCH_SIZE:
            insert_records_batch(articles)
            total_processed += len(articles)
            articles = []
    if articles:
        insert_records_batch(articles)
        total_processed += len(articles)
    return total_processed


def load(_ds, meta_path):
    global ds
    ds = _ds
    start_time = datetime.now()
    logger.info(f"🚀 Starting MedPub data processing at {start_time}")
    xml_files = glob.glob(os.path.join(meta_path, '*.xml'))
    logger.info(f"🔍 Found {len(xml_files)} XML index files to process")
    total_processed = 0
    # Debug
    # parse_xml_file(xml_files[0])
    # return
    # thread_count = math.ceil(os.cpu_count() / 4) if os.cpu_count() else 4
    # logger.info(f"💻 Using {thread_count} threads to process files")
    # with ThreadPoolExecutor(max_workers=thread_count) as executor:
    #     futures = []
    #     for file_path in xml_files:
    #         futures.append(executor.submit(parse_xml_file, file_path))
    #     for future in tqdm(futures, desc="Processing files"):
    #         try:
    #             file_processed = future.result()
    #             total_processed += file_processed
    #         except Exception as e:
    #             logger.error(f"⚠️ Error in worker thread: {e}")
    for file_path in tqdm(xml_files, desc='Processing files'):
        try:
            total_processed += parse_xml_file(file_path)
        except Exception as e:
            logger.error(f"⚠️ Error in worker thread: {e}")
    end_time = datetime.now()
    duration = end_time - start_time
    logger.info(f"🎉 Processing completed at {end_time}")
    logger.info(f"⏰ Total duration: {duration}")
    logger.info(f"🔢 Total records processed: {total_processed}")


__all__ = [
    'load'
]
