import json
import logging
from typing import Type
from pydantic import BaseModel

logger = logging.getLogger(__name__)

def compile_pydantic_to_gbnf(model: Type[BaseModel]) -> str:
    """
    Compiles a Pydantic model into a GBNF (GGML BNF) grammar string for strict JSON output.
    Leverages llama-cpp-python's internal JSON schema to GBNF converter.
    """
    try:
        from llama_cpp.llama_grammar import json_schema_to_gbnf
        
        if hasattr(model, 'model_json_schema'):
            schema = model.model_json_schema()
        else:
            schema = model.schema()
            
        schema_str = json.dumps(schema)
        gbnf_grammar = json_schema_to_gbnf(schema_str)
        return gbnf_grammar
    except ImportError:
        logger.warning("llama_cpp.llama_grammar not found, falling back to basic JSON schema structure.")
        raise NotImplementedError("Manual GBNF generation is complex and best handled by llama.cpp natively. Please install the latest llama-cpp-python.")
    except Exception as e:
        logger.error(f"Error compiling GBNF: {e}")
        raise
