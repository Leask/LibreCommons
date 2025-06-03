"""Base interface for text chunking strategies."""

import logging
from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional, Union


class TextChunker(ABC):
    """Base class for text chunking algorithms.
    
    Text chunkers divide long documents into smaller, semantically-meaningful pieces
    for more effective processing with context-limited models.
    """
    
    @abstractmethod
    def chunk(self, document: str, size: int = 2048, overlap: int = 1, 
              join: bool = True) -> List[str]:
        """Split document into semantically meaningful chunks.
        
        Args:
            document: The text document to split into chunks
            size: Target maximum size for each chunk
            overlap: Number of sentences/fragments to overlap between consecutive chunks
            join: Whether to join the chunk fragments into strings
            
        Returns:
            List of text chunks
        """
        pass
    
    def encode(self, chunks: List[str]) -> List[List[float]]:
        """Encode chunks into vector embeddings.
        
        Default implementation returns None - subclasses should override this
        if they support embeddings.
        
        Args:
            chunks: List of text chunks to encode
            
        Returns:
            List of embeddings for each chunk
        """
        return None
    
    def process(self, document: str, size: int = 2048, overlap: int = 1) -> Optional[List[Dict[str, Any]]]:
        """Process document into chunks and generate embeddings.
        
        Args:
            document: Text document to process
            size: Target maximum size for each chunk
            overlap: Number of sentences/fragments to overlap
            
        Returns:
            List of dictionaries with 'chunk' and 'embedding' keys
        """
        try:
            chunks = self.chunk(document, size, overlap)
            embeddings = self.encode(chunks)
            
            if embeddings:
                return [
                    {'chunk': chunk, 'embedding': embedding} 
                    for chunk, embedding in zip(chunks, embeddings)
                ]
            else:
                return [{'chunk': chunk} for chunk in chunks]
                
        except Exception as e:
            logging.error(f'Error processing document: {e}')
            return None
