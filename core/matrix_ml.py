import numpy as np
from typing import List, Tuple, Optional

class MatrixIntelligence:
    """
    Core matrix algebra engine for Yasumi.
    Executes heavy machine learning operations natively using NumPy.
    """
    
    @staticmethod
    def cosine_similarity_matrix(embeddings: np.ndarray) -> np.ndarray:
        """
        Compute the cosine similarity matrix for a set of neural embeddings.
        This calculates how semantically similar every memory vector is to every other vector.
        
        Args:
            embeddings (np.ndarray): A 2D array of shape (N, D) where N is the number of items and D is dimensionality.
            
        Returns:
            np.ndarray: A 2D array of shape (N, N) containing the similarity scores (-1.0 to 1.0).
        """
        if embeddings.ndim != 2:
            raise ValueError("Embeddings must be a 2D matrix.")
            
        norms = np.linalg.norm(embeddings, axis=1, keepdims=True)
        norms[norms == 0] = 1e-10
        normalized = embeddings / norms
        
        return np.dot(normalized, normalized.T)

    @staticmethod
    def principal_component_analysis(embeddings: np.ndarray, n_components: int) -> Tuple[np.ndarray, np.ndarray]:
        """
        Compresses high-dimensional neural vectors into a lower dimensionality (PCA) 
        without losing massive variance. Vital for when Yasumi's context gets overloaded.
        
        Args:
            embeddings (np.ndarray): The raw NxD embedding matrix.
            n_components (int): Target dimensionality (must be <= D).
            
        Returns:
            Tuple[np.ndarray, np.ndarray]: (Compressed Embeddings (N x n_components), Principal Components (n_components x D))
        """
        if embeddings.ndim != 2:
            raise ValueError("Embeddings must be a 2D matrix.")
            
        N, D = embeddings.shape
        if n_components > D:
            n_components = D
            
        mean_vec = np.mean(embeddings, axis=0)
        centered = embeddings - mean_vec
        
        covariance_matrix = np.cov(centered, rowvar=False)
        
        eigenvalues, eigenvectors = np.linalg.eigh(covariance_matrix)
        
        sorted_indices = np.argsort(eigenvalues)[::-1]
        sorted_eigenvectors = eigenvectors[:, sorted_indices]
        
        principal_components = sorted_eigenvectors[:, :n_components]
        
        compressed_embeddings = np.dot(centered, principal_components)
        
        return compressed_embeddings, principal_components.T

    @staticmethod
    def find_nearest_neighbors(query_vector: np.ndarray, knowledge_matrix: np.ndarray, top_k: int = 5) -> List[int]:
        """
        Fast mathematical retrieval: returns the indices of the top K closest vectors in the matrix.
        """
        if query_vector.ndim == 1:
            query_vector = query_vector.reshape(1, -1)
            
        norms_k = np.linalg.norm(knowledge_matrix, axis=1, keepdims=True)
        norm_q = np.linalg.norm(query_vector)
        
        norms_k[norms_k == 0] = 1e-10
        if norm_q == 0: norm_q = 1e-10
        
        sims = np.dot(knowledge_matrix, query_vector.T) / (norms_k * norm_q)
        sims = sims.flatten()
        
        top_indices = np.argsort(sims)[::-1][:top_k]
        return top_indices.tolist()
