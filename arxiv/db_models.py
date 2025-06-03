from sqlalchemy import (
    create_engine, Column, BigInteger, String, DateTime, func, Integer,
    UniqueConstraint, Index, ForeignKey
)
from sqlalchemy.dialects.postgresql import JSONB, ARRAY
from sqlalchemy.types import LargeBinary
from sqlalchemy.orm import declarative_base, relationship
from pgvector.sqlalchemy import HALFVEC

# Define the base for SQLAlchemy models
Base = declarative_base()

# Model for the ts_arxiv table
class TsArxiv(Base):
    __tablename__ = 'ts_arxiv'
    id = Column(BigInteger, primary_key=True)
    paper_id = Column(String, nullable=False)
    submitter = Column(JSONB, nullable=False)
    authors = Column(JSONB, nullable=False)
    title = Column(String, nullable=False)
    comments = Column(String, nullable=False)
    journal_ref = Column(String, nullable=False)
    doi = Column(String, nullable=False)
    report_no = Column(String, nullable=False)
    categories = Column(JSONB, nullable=False)
    versions = Column(JSONB, nullable=False)
    hash = Column(String, nullable=False)
    url = Column(String, nullable=False)
    origin_storage_id = Column(String(1024), nullable=False, default='')
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now())
    license = Column(String, nullable=False, default='')
    abstract = Column(String, nullable=False, default='')
    processing_status = Column(String(20), default='pending', index=True)
    processing_started_at = Column(DateTime, nullable=True)
    processing_node_id = Column(BigInteger, ForeignKey('ts_processing_node.id'), nullable=True, index=True)
    categories_flat = Column(ARRAY(String), nullable=True, index=True)
    priority = Column(Integer, nullable=True, index=True)

    processing_node = relationship("TsProcessingNode", back_populates="processed_records")

class TsProcessingNode(Base):
    __tablename__ = 'ts_processing_node'
    id = Column(BigInteger, primary_key=True)
    node_identifier = Column(String(255), unique=True, nullable=False, index=True)
    gpu_model = Column(String(255))
    cpu_info = Column(String(255))
    hostname = Column(String(255))
    os_info = Column(String(255))
    python_version = Column(String(100))
    first_seen_at = Column(DateTime, server_default=func.now())
    last_seen_at = Column(DateTime, server_default=func.now())  # Note: Trigger handles updates
    extra_info = Column(JSONB)

    # Define relationship back to the arxiv table
    processed_records = relationship("TsArxiv", back_populates="processing_node")

class TsArxivEmbedText(Base):
    __tablename__ = 'ts_arxiv_embed_text'
    id = Column(BigInteger, primary_key=True, server_default=func.nextval('ts_arxiv_embed_text_id_seq'))
    source_id = Column(BigInteger, nullable=False)
    title = Column(String)
    url = Column(String)
    content_type = Column(String, nullable=False)
    chunk_index = Column(BigInteger, nullable=False)
    chunk_text = Column(String, nullable=False)
    vector = Column(HALFVEC(768))  # Simplified syntax
    model = Column(String, nullable=False)
    app_version = Column(String, nullable=False, default='unknown')
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now())
    original_size = Column(Integer)
    hash = Column(String)

    __table_args__ = (
        UniqueConstraint('source_id', 'content_type', 'chunk_index', name='ts_arxiv_embed_text_unique_source_content_type_chunk'),
    )

class TsArxivEmbedImage(Base):
    __tablename__ = 'ts_arxiv_embed_image'
    id = Column(BigInteger, primary_key=True, server_default=func.nextval('ts_arxiv_embed_image_id_seq'))
    source_id = Column(BigInteger, nullable=False)
    title = Column(String)
    url = Column(String)
    content_type = Column(String, nullable=False)
    chunk_index = Column(BigInteger, nullable=False)
    chunk_text = Column(String, nullable=False)
    vector = Column(HALFVEC(1152))  # Simplified syntax
    model = Column(String, nullable=False)
    app_version = Column(String, nullable=False, default='unknown')
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now())
    original_size = Column(Integer)
    hash = Column(String)

    __table_args__ = (
        UniqueConstraint('source_id', 'content_type', 'chunk_index', name='ts_arxiv_embed_image_unique_source_content_type_chunk'),
    )
