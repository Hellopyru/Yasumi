import os
import logging
from typing import List, Dict, Any

logger = logging.getLogger(__name__)

class RAGMemory:
    """
    Retrieval-Augmented Generation (RAG) memory using LanceDB.
    Embeds texts using the MLMEmbedder and stores them for semantic search.
    """
    def __init__(self, db_path: str = None):
        self.db_path = db_path or os.path.expanduser("~/.yasumi/lancedb")
        self.table_name = "knowledge_base"
        self._embedder = None
        self._db = None
        self._table = None

    def _get_db(self):
        try:
            import lancedb
        except ImportError:
            raise ImportError("lancedb is not installed. Please install it.")
        
        if not self._db:
            os.makedirs(self.db_path, exist_ok=True)
            self._db = lancedb.connect(self.db_path)
            
            if self.table_name not in self._db.table_names():
                self._table = None 
            else:
                self._table = self._db.open_table(self.table_name)
                
        return self._db

    def _get_embedder(self):
        if not self._embedder:
            from core.native_ai.models.mlm_embedder import MLMEmbedder
            self._embedder = MLMEmbedder()
        return self._embedder

    def add_texts(self, texts: List[str], metadatas: List[Dict[str, Any]] = None):
        """Add new knowledge texts to the RAG memory."""
        if not texts:
            return

        embedder = self._get_embedder()
        embeddings = embedder.embed(texts)

        if metadatas is None:
            metadatas = [{} for _ in texts]

        data = []
        for i, text in enumerate(texts):
            data.append({
                "vector": embeddings[i].tolist(),
                "text": text,
                "metadata": str(metadatas[i])
            })

        db = self._get_db()
        if self.table_name not in db.table_names():
            self._table = db.create_table(self.table_name, data=data)
        else:
            self._table = db.open_table(self.table_name)
            self._table.add(data)
            
        logger.info(f"Added {len(texts)} entries to RAG memory.")

    def search(self, query: str, limit: int = 3) -> List[Dict[str, Any]]:
        """Search the RAG memory for relevant context."""
        db = self._get_db()
        if self.table_name not in db.table_names():
            return []

        embedder = self._get_embedder()
        query_embedding = embedder.embed([query])[0]

        table = db.open_table(self.table_name)
        results = table.search(query_embedding.tolist()).limit(limit).to_list()
        
        return results
