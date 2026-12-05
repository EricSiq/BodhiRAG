"""
BodhiRAG LLM Service
Primary: Qwen 3.5 (Qwen/Qwen3.5-9B-Instruct) via HF Inference API or local weights.
Final fallback: Template-based synthesis when no token or local model is configured.
"""

import os
import json
import time
import logging
import requests
from typing import Optional, Dict, Any, List
from enum import Enum

logger = logging.getLogger(__name__)


class LLMProvider(str, Enum):
    """Supported LLM providers."""
    MISTRAL_HF = "mistral"
    QWEN_LOCAL = "qwen"
    TEMPLATE = "template"


# ---------------------------------------------------------------------------
# Model configuration: configurable via environment
# ---------------------------------------------------------------------------
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "qwen").lower()

# Model endpoints (Qwen 3.5 primary)
QWEN_MODEL = os.environ.get("QWEN_MODEL", "Qwen/Qwen3.5-9B-Instruct")
MISTRAL_MODEL = os.environ.get("MISTRAL_MODEL", "mistralai/Mistral-7B-Instruct-v0.3")

HF_API_URL_QWEN = f"https://api-inference.huggingface.co/models/{QWEN_MODEL}"
HF_API_URL_MISTRAL = f"https://api-inference.huggingface.co/models/{MISTRAL_MODEL}"

HF_TOKEN = os.environ.get("HF_TOKEN", "")

# Local model path (for Qwen)
QWEN_LOCAL_PATH = os.environ.get("QWEN_LOCAL_PATH", "")
QWEN_LOCAL_ENABLED = os.environ.get("QWEN_LOCAL_ENABLED", "false").lower() == "true"


# ---------------------------------------------------------------------------
# Routing schema for Qwen structured output
# ---------------------------------------------------------------------------

ROUTING_SCHEMA = {
    "type": "object",
    "properties": {
        "route": {
            "type": "string",
            "enum": ["semantic", "graph", "hybrid", "clarify"]
        },
        "reason": {"type": "string"},
        "entities": {
            "type": "array",
            "items": {"type": "string"}
        },
        "filters": {"type": "object"},
        "needs_clarification": {"type": "boolean"},
        "clarification_question": {"type": "string"}
    },
    "required": ["route"]
}


# ---------------------------------------------------------------------------
# Core inference function
# ---------------------------------------------------------------------------

def _get_api_url() -> str:
    """Get the appropriate HF Inference API URL."""
    if LLM_PROVIDER == "mistral":
        return HF_API_URL_MISTRAL
    return HF_API_URL_QWEN


def _hf_inference(
    prompt: str = "",
    max_new_tokens: int = 512,
    temperature: float = 0.3,
    messages: Optional[List[Dict[str, str]]] = None,
) -> str:
    """
    Call the HF Inference API with primary Qwen 3.5 routing and fallback.
    Accepts structured `messages` directly for chat_completion to avoid double-wrapping ChatML.
    """
    if not HF_TOKEN:
        logger.warning("HF_TOKEN not set: cannot call HF API")
        return ""

    chat_messages = messages or [{"role": "user", "content": prompt}]

    # Try using huggingface_hub InferenceClient chat_completion first for Qwen 3.5
    try:
        from huggingface_hub import InferenceClient
        client = InferenceClient(token=HF_TOKEN, timeout=60)
        response = client.chat_completion(
            model=QWEN_MODEL,
            messages=chat_messages,
            max_tokens=max_new_tokens,
            temperature=temperature,
        )
        if response and response.choices:
            content = response.choices[0].message.content
            if content and content.strip():
                return content.strip()
    except Exception as e:
        logger.info(f"InferenceClient chat_completion with {QWEN_MODEL} returned: {e}; falling back to raw REST API")

    raw_prompt = prompt
    if not raw_prompt and messages:
        raw_prompt = "\n\n".join(m.get("content", "") for m in messages)

    api_url = _get_api_url()
    headers = {"Authorization": f"Bearer {HF_TOKEN}"}
    payload = {
        "inputs": raw_prompt,
        "parameters": {
            "max_new_tokens": max_new_tokens,
            "temperature": temperature,
            "return_full_text": False,
            "do_sample": True,
            "top_p": 0.9,
        },
        "options": {"wait_for_model": True},
    }

    for attempt in range(3):
        try:
            response = requests.post(api_url, headers=headers, json=payload, timeout=90)

            if response.status_code == 503:
                # Model is loading: wait and retry
                wait = int(response.headers.get("X-WaitFor", 20))
                logger.info(f"Model loading, waiting {wait}s (attempt {attempt + 1})")
                time.sleep(min(wait, 30))
                continue

            if response.status_code == 429:
                logger.warning("Rate limited, waiting 10s")
                time.sleep(10)
                continue

            response.raise_for_status()
            data = response.json()

            if isinstance(data, list) and data:
                return data[0].get("generated_text", "").strip()
            elif isinstance(data, dict) and "generated_text" in data:
                return data["generated_text"].strip()
            else:
                logger.error(f"Unexpected API response format: {data}")
                return ""

        except requests.exceptions.Timeout:
            logger.warning(f"Request timeout (attempt {attempt + 1})")
            if attempt == 2:
                raise
            time.sleep(5)
        except Exception as e:
            logger.error(f"HF Inference error: {e}")
            if attempt == 2:
                raise
            time.sleep(3)

    return ""


def _local_qwen_inference(prompt: str, max_new_tokens: int = 512, temperature: float = 0.3) -> str:
    """
    Call local Qwen model if available.
    Falls back to HF API if local model not configured.
    """
    if not QWEN_LOCAL_ENABLED:
        return _hf_inference(prompt, max_new_tokens, temperature)
    
    try:
        # Import transformers only if local model is enabled
        from transformers import AutoModelForCausalLM, AutoTokenizer
        import torch
        
        # Load model (cached after first load)
        if not hasattr(_local_qwen_inference, '_model'):
            logger.info(f"Loading local Qwen model from {QWEN_LOCAL_PATH or QWEN_MODEL}")
            tokenizer = AutoTokenizer.from_pretrained(QWEN_LOCAL_PATH or QWEN_MODEL)
            model = AutoModelForCausalLM.from_pretrained(
                QWEN_LOCAL_PATH or QWEN_MODEL,
                torch_dtype=torch.float16 if torch.cuda.is_available() else torch.float32,
                device_map="auto" if torch.cuda.is_available() else None
            )
            _local_qwen_inference._model = model
            _local_qwen_inference._tokenizer = tokenizer
        
        tokenizer = _local_qwen_inference._tokenizer
        model = _local_qwen_inference._model
        
        inputs = tokenizer(prompt, return_tensors="pt")
        if torch.cuda.is_available():
            inputs = inputs.to("cuda")
        
        with torch.no_grad():
            outputs = model.generate(
                **inputs,
                max_new_tokens=max_new_tokens,
                temperature=temperature,
                do_sample=True,
                top_p=0.9,
            )
        
        generated = tokenizer.decode(outputs[0][inputs['input_ids'].shape[1]:], skip_special_tokens=True)
        return generated.strip()
        
    except Exception as e:
        logger.error(f"Local Qwen inference failed: {e}")
        logger.info("Falling back to HF API")
        return _hf_inference(prompt, max_new_tokens, temperature)


# ---------------------------------------------------------------------------
# Routing with Qwen (structured output)
# ---------------------------------------------------------------------------

ROUTING_PROMPT = """Analyze this research question and determine the best retrieval strategy.

Question: {query}

Return a JSON object with these fields:
- route: "semantic" (search literature), "graph" (explore relationships), "hybrid" (both), or "clarify" (ambiguous)
- reason: brief explanation of the routing decision
- entities: list of named entities mentioned
- needs_clarification: true if question is ambiguous

Examples:
- "What causes bone loss?" → graph (causal relationship)
- "Describe microgravity effects" → semantic (overview)
- "How does radiation affect DNA repair?" → hybrid (mechanism + literature)
- "What about space?" → clarify (too vague)

Return ONLY the JSON object, no other text."""


def classify_route_with_qwen(query: str) -> Dict[str, Any]:
    """
    Use Qwen to classify query routing with structured output.
    Returns dict with route, reason, entities, needs_clarification.
    Falls back to keyword routing if Qwen unavailable.
    """
    if LLM_PROVIDER not in ["qwen", "mistral"] or (not HF_TOKEN and not QWEN_LOCAL_ENABLED):
        return _fallback_route_classification(query)
    
    try:
        prompt = ROUTING_PROMPT.format(query=query)
        raw = _local_qwen_inference(prompt, max_new_tokens=300, temperature=0.1) if QWEN_LOCAL_ENABLED else _hf_inference(prompt, max_new_tokens=300, temperature=0.1)
        
        if not raw:
            return _fallback_route_classification(query)
        
        # Extract JSON
        if "```json" in raw:
            raw = raw.split("```json")[1].split("```")[0]
        elif "```" in raw:
            raw = raw.split("```")[1].split("```")[0]
        
        start = raw.find("{")
        end = raw.rfind("}") + 1
        if start >= 0 and end > start:
            result = json.loads(raw[start:end])
            # Validate route is valid
            if result.get("route") not in ["semantic", "graph", "hybrid", "clarify"]:
                result["route"] = "hybrid"
            return result
        
        return _fallback_route_classification(query)
        
    except (json.JSONDecodeError, Exception) as e:
        logger.warning(f"Route classification failed: {e}")
        return _fallback_route_classification(query)


def _fallback_route_classification(query: str) -> Dict[str, Any]:
    """Keyword-based fallback routing."""
    q = query.lower()
    
    # Graph patterns (relationships, mechanisms, causality)
    graph_patterns = [
        "relationship", "effect", "cause", "impact", "influence",
        "how does", "what causes", "what affects", "mechanism",
        "interaction", "pathway", "link between", "connection",
    ]
    
    # Semantic patterns (descriptions, overviews)
    semantic_patterns = [
        "describe", "what is", "explain", "overview", "summary",
        "information about", "details about", "tell me about",
        "background", "introduction", "review",
    ]
    
    if any(p in q for p in graph_patterns):
        return {
            "route": "hybrid",
            "reason": "Query asks about causal relationships; combining graph and literature",
            "entities": [],
            "needs_clarification": False,
        }
    elif any(p in q for p in semantic_patterns):
        return {"route": "semantic", "reason": "Query asks for description or overview", "entities": [], "needs_clarification": False}
    else:
        return {"route": "hybrid", "reason": "Query may benefit from both sources", "entities": [], "needs_clarification": False}


# ---------------------------------------------------------------------------
# RAG answer synthesis
# ---------------------------------------------------------------------------

RAG_SYSTEM_PROMPT_MISTRAL = """You are BodhiRAG, an expert AI assistant specializing in NASA space biology research. 
You answer questions based on peer-reviewed research from NASA's Bioscience program.
Be precise, cite the provided context, and note limitations clearly.
If the context is insufficient, say so rather than hallucinating."""

RAG_SYSTEM_PROMPT_QWEN = """You are BodhiRAG, an expert AI assistant specializing in NASA space biology research.
You answer questions based on peer-reviewed research from NASA's Bioscience program.

Guidelines:
1. Provide direct, evidence-based answers
2. Use [S1], [S2] citations to reference sources
3. Note when evidence is incomplete or conflicting
4. Suggest 1-2 follow-up questions based on the corpus

Do not make claims without citation support."""


def _build_context_str(kg_results: list, vs_results: list) -> str:
    """Format KG and vector search results into a shared context block."""
    context_parts = []

    if kg_results:
        kg_section = "## Knowledge Graph Relationships\n"
        for i, rel in enumerate(kg_results[:6], 1):
            subj = rel.get("subject", "")
            pred = rel.get("relationship", "")
            obj = rel.get("object", "")
            evidence = rel.get("evidence", "")
            kg_section += f"{i}. **{subj}** -> *{pred}* -> **{obj}**"
            if evidence:
                kg_section += f"\n   Evidence: \"{evidence[:150]}\""
            kg_section += "\n"
        context_parts.append(kg_section)

    if vs_results:
        vs_section = "## Research Literature\n"
        for i, doc in enumerate(vs_results[:4], 1):
            content = doc.get("content", "")[:400]
            title = doc.get("metadata", {}).get("source_title", "NASA Publication")
            score = doc.get("score", 0)
            vs_section += f"**[S{i}]** *{title}* (relevance: {score:.2f})\n{content}\n\n"
        context_parts.append(vs_section)

    return "\n".join(context_parts) if context_parts else "No specific context retrieved from the knowledge base."


def build_rag_messages(
    query: str,
    kg_results: list,
    vs_results: list,
    provider: str = "qwen",
) -> List[Dict[str, str]]:
    """Build structured chat messages without raw ChatML tags (for InferenceClient.chat_completion)."""
    context_str = _build_context_str(kg_results, vs_results)
    system_prompt = RAG_SYSTEM_PROMPT_QWEN if provider == "qwen" else RAG_SYSTEM_PROMPT_MISTRAL
    user_prompt = (
        f"## Research Context\n{context_str}\n\n## Question\n{query}\n\n"
        f"Provide a comprehensive, evidence-based answer with citations [S1], [S2] where appropriate."
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def build_rag_prompt(
    query: str,
    kg_results: list,
    vs_results: list,
    provider: str = "qwen",
) -> str:
    """Build a raw text-generation RAG prompt (for local/legacy text-generation endpoints)."""
    msgs = build_rag_messages(query, kg_results, vs_results, provider=provider)
    system_prompt = msgs[0]["content"]
    user_prompt = msgs[1]["content"]

    if provider == "qwen":
        return (
            f"<|im_start|>system\n{system_prompt}<|im_end|>\n"
            f"<|im_start|>user\n{user_prompt}<|im_end|>\n"
            f"<|im_start|>assistant\n"
        )
    return f"[INST] {system_prompt}\n\n{user_prompt} [/INST]"


def generate_answer(
    query: str,
    kg_results: list,
    vs_results: list,
) -> str:
    """
    Generate an LLM-powered answer using configured provider.
    Falls back to template synthesis if no model is available.
    """
    if LLM_PROVIDER == "template" or (not HF_TOKEN and not QWEN_LOCAL_ENABLED):
        return _template_fallback(query, kg_results, vs_results)

    try:
        provider = LLM_PROVIDER if LLM_PROVIDER in ["qwen", "mistral"] else "qwen"
        
        if QWEN_LOCAL_ENABLED:
            prompt = build_rag_prompt(query, kg_results, vs_results, provider)
            answer = _local_qwen_inference(prompt, max_new_tokens=800, temperature=0.3)
        else:
            messages = build_rag_messages(query, kg_results, vs_results, provider)
            answer = _hf_inference(messages=messages, max_new_tokens=800, temperature=0.3)
        
        if not answer:
            logger.warning("Empty response from LLM, using fallback")
            return _template_fallback(query, kg_results, vs_results)
        
        return answer

    except Exception as e:
        logger.error(f"LLM generation failed: {e}")
        return _template_fallback(query, kg_results, vs_results)


# ---------------------------------------------------------------------------
# Knowledge extraction via LLM
# ---------------------------------------------------------------------------

EXTRACTION_PROMPT_TEMPLATE = """Extract structured knowledge from this NASA space biology text.

Return ONLY valid JSON with this exact format:
{{
  "entities": [
    {{"name": "entity name", "entity_type": "Environment|Organism|Biological_Process|Biomolecule|Technology|Location"}}
  ],
  "triples": [
    {{"subject": "entity1", "relationship": "causes|inhibits|affects|measured_in|mitigated_by|studied_in|shows_effect", "object": "entity2", "evidence_span": "exact quote from text"}}
  ]
}}

Text to analyze:
{text}

Rules:
- Only use the exact relationship types listed
- Only extract relationships explicitly stated in the text
- evidence_span must be a real quote from the text
- Return valid JSON only, no other text"""


def extract_triples_from_text(text: str) -> dict:
    """
    Use LLM to extract entities and relationship triples from text.
    Returns dict with 'entities' and 'triples' lists.
    """
    if not HF_TOKEN and not QWEN_LOCAL_ENABLED:
        return {"entities": [], "triples": []}

    try:
        prompt = EXTRACTION_PROMPT_TEMPLATE.format(text=text[:1500])
        
        if QWEN_LOCAL_ENABLED:
            raw = _local_qwen_inference(prompt, max_new_tokens=800, temperature=0.1)
        else:
            raw = _hf_inference(prompt, max_new_tokens=800, temperature=0.1)
        
        # Extract JSON from response
        if "```json" in raw:
            raw = raw.split("```json")[1].split("```")[0]
        elif "```" in raw:
            raw = raw.split("```")[1].split("```")[0]
        
        # Find first { and last }
        start = raw.find("{")
        end = raw.rfind("}") + 1
        if start >= 0 and end > start:
            json_str = raw[start:end]
            return json.loads(json_str)
        
        return {"entities": [], "triples": []}
    
    except (json.JSONDecodeError, Exception) as e:
        logger.warning(f"Triple extraction failed: {e}")
        return {"entities": [], "triples": []}


# ---------------------------------------------------------------------------
# Template fallback (no HF_TOKEN or Qwen)
# ---------------------------------------------------------------------------

def _clean_excerpt(text: str, max_len: int = 260) -> str:
    """Strip markdown headers/links and truncate cleanly at a word boundary."""
    import re
    cleaned = re.sub(r'\[([^\]]+)\]\([^\)]+\)', r'\1', text or "")
    cleaned = re.sub(r'#+\s*', '', cleaned)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[:max_len].rsplit(" ", 1)[0] + "..."


def _template_fallback(query: str, kg_results: list, vs_results: list) -> str:
    """Clean, evidence-grounded synthesis when no LLM token is configured."""
    lines = []

    if vs_results:
        lines.append("**Key Findings from NASA Literature:**")
        for i, doc in enumerate(vs_results[:3], 1):
            meta = doc.get("metadata", {}) or {}
            raw_title = meta.get("source_title", "")
            doc_id = meta.get("doc_id", "").replace("PMC_", "PMC")
            title = raw_title if raw_title and raw_title != "Unknown" else (
                f"NASA Publication ({doc_id})" if doc_id else f"NASA Publication #{i}"
            )
            excerpt = _clean_excerpt(doc.get("content", ""), max_len=260)
            lines.append(f"\n**[S{i}] {title}**\n{excerpt}")

    if kg_results:
        lines.append("\n**Knowledge Graph Relationships:**")
        for rel in kg_results[:6]:
            s = rel.get("subject", "?")
            p = rel.get("relationship", "relates_to")
            o = rel.get("object", "?")
            count = rel.get("support_count", 1)
            suffix = f" *(supported by {count} passages)*" if count > 1 else ""
            lines.append(f"- **{s}** `{p}` **{o}**{suffix}")
            ev = _clean_excerpt(rel.get("evidence", ""), max_len=140)
            if ev:
                lines.append(f"  > {ev}")

    if not kg_results and not vs_results:
        lines.append(
            "No matching evidence found in the knowledge base. "
            "Try rephrasing your query or switching retrieval mode."
        )

    lines.append("\n*Evidence-only mode active. Configure `HF_TOKEN` in Space Settings for Qwen 3.5 synthesis.*")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Model status utilities
# ---------------------------------------------------------------------------

def get_model_status() -> Dict[str, Any]:
    """Get current model configuration and availability status."""
    return {
        "provider": LLM_PROVIDER,
        "model": MISTRAL_MODEL if LLM_PROVIDER == "mistral" else QWEN_MODEL,
        "hf_token_set": bool(HF_TOKEN),
        "qwen_local_enabled": QWEN_LOCAL_ENABLED,
        "qwen_local_path": QWEN_LOCAL_PATH if QWEN_LOCAL_ENABLED else None,
    }

