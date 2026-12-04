"""
BodhiRAG: NASA Space Biology Knowledge Engine
================================================
Hybrid RAG system combining Knowledge Graph (Neo4j) with Vector Store (ChromaDB)
and LLM-powered answer synthesis (Mistral/Qwen via HF Inference API).

Implements UX from FRONTEND_UX_DESIGN.md and architecture from PIPELINE_ARCHITECTURE_AND_DATA_CONTRACTS.md

Built for NASA Space Apps Challenge 2025.
"""

import os
import sys
import logging
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, List, Optional, Tuple

# Hotfix for Gradio 4.x schema generator with Pydantic 2.x
# In Gradio 4.44.x, gradio_client.utils._json_schema_to_python_type assumes
# schema properties are dicts, but Pydantic 2 emits boolean subschemas
# (e.g. additionalProperties: true) which causes:
# TypeError: argument of type 'bool' is not iterable and APIInfoParseError
try:
    import gradio_client.utils as _gcu
    _orig_json_schema = _gcu._json_schema_to_python_type
    _orig_get_type = _gcu.get_type

    def _safe_get_type(schema):
        if isinstance(schema, bool):
            return "boolean"
        if not isinstance(schema, dict):
            return "unknown"
        return _orig_get_type(schema)

    def _safe_json_schema_to_python_type(schema, defs=None):
        if isinstance(schema, bool):
            return "Any" if schema else "dict"
        if not isinstance(schema, dict):
            return "Any"
        return _orig_json_schema(schema, defs)

    _gcu.get_type = _safe_get_type
    _gcu._json_schema_to_python_type = _safe_json_schema_to_python_type
except Exception:
    pass

# Hotfix for Starlette 1.0+ Jinja2 TemplateResponse positional signature change
# Gradio 4.x calls TemplateResponse("name.html", {"request": request})
# Starlette 1.0+ expects TemplateResponse(request, "name.html", context)
try:
    from starlette.templating import Jinja2Templates
    _old_template_response = Jinja2Templates.TemplateResponse

    def _safe_template_response(self, *args, **kwargs):
        if len(args) >= 2 and isinstance(args[1], dict):
            name, context = args[0], args[1]
            request = context.get("request")
            return _old_template_response(self, request, name, context, **kwargs)
        return _old_template_response(self, *args, **kwargs)

    Jinja2Templates.TemplateResponse = _safe_template_response
except Exception:
    pass

import gradio as gr

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("bodhirag")

# Import BodhiRAG components
from src.graph_rag.graph_connector import KnowledgeGraphConnector
from src.graph_rag.vector_connector import VectorStoreConnector
from src.graph_rag.agent_router import HybridRAGAgent
from src.data_ingestion import extract_knowledge_from_chunk
from src.data_ingestion.document_loader import extract_publication_data
from src.data_ingestion.simple_loader import load_and_chunk_documents_simple
from langchain_core.documents import Document

# Import new components
from src.core.config import settings
from src.models import OperatingMode, ServiceState, QueryRoute
from src.services.health_manager import (
    ServiceHealthManager, 
    get_health_manager,
    initialize_health_manager
)
from src.services.llm_inference import (
    generate_answer, 
    classify_route_with_qwen,
    get_model_status
)
from src.ui.evidence_formatter import (
    EvidenceFormatter, 
    build_answer_with_citations,
    format_status_bar
)

# Check Docling availability
try:
    from src.data_ingestion.document_loader import DOCLING_AVAILABLE
except ImportError:
    DOCLING_AVAILABLE = False

# ---------------------------------------------------------------------------
# Initialize components
# ---------------------------------------------------------------------------

# Initialize health manager with operating mode
health_manager = initialize_health_manager(settings.operating_mode)

# Initialize connectors
kg_connector = KnowledgeGraphConnector(
    uri=settings.neo4j_uri,
    username=settings.neo4j_username,
    password=settings.neo4j_password,
)
vs_connector = VectorStoreConnector()
agent = HybridRAGAgent(kg_connector, vs_connector)

# Evidence formatter
evidence_formatter = EvidenceFormatter()

# ---------------------------------------------------------------------------
# Service state management
# ---------------------------------------------------------------------------

def update_service_health():
    """Update health status for all services."""
    # Check vector store
    health_manager.check_vector_store(vs_connector)
    
    # Check graph
    health_manager.check_graph(kg_connector)
    
    # Check generation
    model_status = get_model_status()
    health_manager.check_generation(
        model_status["provider"],
        model_status["hf_token_set"]
    )
    
    return health_manager.get_health()

def get_service_state_message() -> str:
    """Get user-facing service state message."""
    return health_manager.get_state_message()

# ---------------------------------------------------------------------------
# Query routing with mode selector
# ---------------------------------------------------------------------------

def determine_route_from_mode(mode: str, query: str) -> str:
    """
    Determine retrieval route based on user-selected mode.
    Implements mode selector from FRONTEND_UX_DESIGN.md
    """
    if mode == "Auto":
        # Use Qwen/LLM-based routing
        routing = classify_route_with_qwen(query)
        return routing.get("route", "hybrid")
    elif mode == "Literature":
        return "semantic"
    elif mode == "Relationships":
        return "graph"
    elif mode == "Both":
        return "hybrid"
    else:
        return "hybrid"

# ---------------------------------------------------------------------------
# Core query function (updated with evidence cards)
# ---------------------------------------------------------------------------

def query_bodhirag(
    query: str, 
    mode: str, 
    history: List,
    advanced_kg: bool = True,
    advanced_vector: bool = True,
    max_results: int = 5
) -> Tuple[List, str, Any, str]:
    """
    Main query handler with mode-based routing and evidence cards.
    Implements answer format from FRONTEND_UX_DESIGN.md
    """
    if not query or not query.strip():
        yield history or [], history or [], "*Please enter a question.*", None, "", "*Graph paths will appear here after a query.*"
        return

    history = history or []

    # Show loading message
    history.append((query, "Searching knowledge base..."))
    yield history, history, "", None, "", "*Searching graph paths...*"

    try:
        # Update health
        health = update_service_health()
        
        # Determine route from mode
        route = determine_route_from_mode(mode, query)
        
        # Determine which sources to use based on route and availability
        # With in-memory fallback, graph retrieval is available whenever advanced_kg is enabled
        use_kg = (route in ["graph", "hybrid"]) and advanced_kg
        use_vector = (route in ["semantic", "hybrid"]) and advanced_vector and health.vector_available

        # Connect to remote Neo4j if configured; otherwise in-memory graph fallback handles it
        if use_kg and health.graph_available:
            kg_connector.connect()

        # Initialize vector store if needed
        if use_vector:
            vs_connector.initialize_store()

        # Execute retrieval
        result = agent.route_query(query, use_kg, use_vector, n_results=int(max_results))
        answer = result["final_answer"]
        kg_results = result["kg_results"]
        vs_results = result["vs_results"]
        query_type = route
        
        # Build evidence panel with route badge
        evidence_md = evidence_formatter.format_retrieval_results(
            kg_results, vs_results, route
        )
        
        # Build complete answer with citations
        complete_answer = build_answer_with_citations(
            answer,
            kg_results,
            vs_results,
            route,
            model_available=health.generation_available
        )

        # Build KG graph visualization (optional)
        kg_fig = None
        try:
            from src.graph_rag.graph_visualizer import build_kg_graph
            if kg_results:
                kg_fig = build_kg_graph(
                    kg_results,
                    title=f"Knowledge Graph: {query[:40]}{'...' if len(query) > 40 else ''}",
                )
        except Exception as e:
            logger.warning(f"Graph visualization failed: {e}")

        # Build stats with route badge and latency telemetry
        route_badge = {
            "semantic": "Literature Search",
            "graph": "Graph Retrieval", 
            "hybrid": "Hybrid Search"
        }.get(route, route)
        
        ret_stats = result.get("retrieval_stats", {})
        total_ms = ret_stats.get("total_latency_ms", 0)
        kg_ms = ret_stats.get("kg_latency_ms", 0)
        vs_ms = ret_stats.get("vs_latency_ms", 0)
        gen_ms = ret_stats.get("generation_latency_ms", 0)

        stats_text = (
            f"**{route_badge}** | "
            f"Graph: **{len(kg_results)}** relations ({kg_ms}ms) | "
            f"Literature: **{len(vs_results)}** passages ({vs_ms}ms) | "
            f"Synthesis: {gen_ms}ms | "
            f"Total: {total_ms}ms"
        )

        # Update history with complete answer
        history[-1] = (query, complete_answer)

        # Build textual graph path disclosure
        graph_paths_md = evidence_formatter.format_graph_path_disclosure(kg_results)

        if use_kg:
            kg_connector.close()

        yield history, history, evidence_md, kg_fig, stats_text, graph_paths_md

    except Exception as e:
        logger.error(f"Query failed: {e}", exc_info=True)
        history[-1] = (query, f"Error: {str(e)}\n\nPlease try again or check the logs.")
        yield history, history, "", None, "", "*Graph paths unavailable due to error.*"

        if use_kg:
            try:
                kg_connector.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Status bar (user-facing language)
# ---------------------------------------------------------------------------

def get_connection_status() -> Tuple[bool, bool, int, bool, int, str]:
    """Return connection status for all services."""
    health = update_service_health()
    return (
        health.vector_available,
        health.graph_available, 
        health.generation_available,
        health.vector_document_count,
        health.graph_entity_count,
        health.generation_model
    )


def format_status_html_user_facing(
    vector_ok: bool,
    graph_ok: bool,
    generation_ok: bool,
    vector_count: int,
    graph_count: int,
    model_name: str
) -> str:
    """Generate status bar with user-facing language."""
    return format_status_bar(
        vector_available=vector_ok,
        graph_available=graph_ok,
        generation_available=generation_ok,
        vector_count=vector_count,
        graph_count=graph_count,
        model_name=model_name,
        operating_mode=settings.operating_mode.value
    )


# ---------------------------------------------------------------------------
# Pipeline function (with preflight checks)
# ---------------------------------------------------------------------------

def run_pipeline_with_preflight(max_docs: int, csv_file):
    """Run the data ingestion pipeline with preflight checks and progress."""
    # Check if ingestion is allowed
    if not settings.is_maintainer_mode():
        yield "⚠️ **Ingestion is disabled in this mode.**\n\nSet `OPERATING_MODE=maintainer_ingest` to enable corpus builds."
        return
    
    status = "**Pipeline Preflight Checks**\n\n"
    yield status
    
    # Preflight checks
    health = update_service_health()
    
    checks = []
    checks.append(f"✅ Parser available: {'Docling' if DOCLING_AVAILABLE else 'Simple HTML loader'}")
    checks.append(f"{'✅' if health.vector_available else '❌'} Vector store: {'Ready' if health.vector_available else 'Not available'}")
    checks.append(f"{'✅' if health.graph_available else '⚠️'} Graph database: {'Connected' if health.graph_available else 'Not configured (optional)'}")
    checks.append(f"{'✅' if health.generation_available else '⚠️'} Model: {health.generation_model or 'Template fallback'}")
    
    status += "\n".join(checks) + "\n\n"
    yield status
    
    if csv_file is None:
        yield status + "❌ **Error: Please upload a CSV file first.**\n"
        return

    csv_path = csv_file if isinstance(csv_file, str) else csv_file.name

    # Phase 1: Load publications
    status += "---\n### Phase 1: Data Ingestion\n"
    yield status

    publication_data = extract_publication_data(csv_path)
    if not publication_data:
        yield status + "❌ **Error: No valid PMC links found in CSV.**\n"
        return

    status += f"Found **{len(publication_data)}** publications in CSV\n"
    yield status

    log_lines = []
    def progress_cb(msg):
        log_lines.append(msg.strip())

    documents = load_and_chunk_documents_simple(
        publication_data=publication_data,
        max_docs=int(max_docs),
        chunk_size=1000,
        progress_callback=progress_cb,
    )

    if log_lines:
        status += "```\n" + "\n".join(log_lines[-10:]) + "\n```\n\n"

    status += f"Loaded and chunked **{len(documents)}** document chunks\n\n"
    yield status

    if not documents:
        yield status + "❌ **Error: No documents could be processed.**\n"
        return

    # Phase 2: Knowledge Extraction
    status += "---\n### Phase 2: Knowledge Extraction\n"
    yield status

    all_triples = []
    extract_limit = min(10, len(documents))
    for i, doc in enumerate(documents[:extract_limit]):
        triples = extract_knowledge_from_chunk(doc)
        all_triples.extend(triples)
        if (i + 1) % 3 == 0:
            status += f"  `[{i+1}/{extract_limit}]` {len(all_triples)} triples extracted\n"
            yield status

    status += f"Extracted **{len(all_triples)}** knowledge triples\n\n"
    yield status

    # Phase 3: Knowledge Graph
    status += "---\n### Phase 3: Knowledge Graph Population\n"
    yield status

    kg_results_data = None
    if health.graph_available and kg_connector.connect():
        kg_results_data = kg_connector.populate_graph(all_triples)
        kg_connector.close()
        status += (
            f"KG populated: "
            f"**{kg_results_data.get('entities_created', 0)} entities**, "
            f"**{kg_results_data.get('relationships_created', 0)} relationships**\n\n"
        )
    else:
        status += "Neo4j not configured: skipping KG (add `NEO4J_*` secrets)\n\n"
    yield status

    # Phase 4: Vector Store
    status += "---\n### Phase 4: Vector Store Population\n"
    yield status

    vs_connector.initialize_store()
    vs_result = vs_connector.populate_store(documents)
    status += f"Vector store: **{vs_result.get('documents_added', 0)} chunks** added\n\n"
    yield status

    # Summary
    status += "---\n### Pipeline Complete!\n\n"
    status += f"| Metric | Value |\n|--------|-------|\n"
    status += f"| Documents loaded | {len(documents)} |\n"
    status += f"| Triples extracted | {len(all_triples)} |\n"
    if kg_results_data:
        status += f"| KG entities | {kg_results_data.get('entities_created', 0)} |\n"
        status += f"| KG relationships | {kg_results_data.get('relationships_created', 0)} |\n"
    status += f"| Vector chunks | {vs_result.get('documents_added', 0)} |\n\n"
    status += "**Your knowledge base has been updated.**"
    yield status


# ---------------------------------------------------------------------------
# Statistics function (Explore tab)
# ---------------------------------------------------------------------------

def get_explore_stats():
    """Return formatted statistics for the Explore tab."""
    health = update_service_health()
    
    text = f"*Last updated: {datetime.now().strftime('%H:%M:%S')}*\n\n"
    
    # Corpus coverage
    text += "### Corpus Coverage\n\n"
    
    if health.vector_available and health.vector_document_count > 0:
        text += f"| Metric | Value |\n|--------|-------|\n"
        text += f"| Literature chunks | {health.vector_document_count:,} |\n"
        
        if health.graph_available and health.graph_entity_count > 0:
            text += f"| Graph entities | {health.graph_entity_count:,} |\n"
        
        # Corpus build info
        if settings.corpus_build_id:
            text += f"\n**Corpus Build:** `{settings.corpus_build_id}`\n"
        else:
            text += f"\n**Corpus Build:** Pre-seeded demo corpus\n"
    else:
        text += "**No corpus installed.** Run the data pipeline or use the pre-seeded demo.\n"
    
    # Model status
    text += "\n---\n### Model Status\n\n"
    if health.generation_available:
        text += f"**{health.generation_model}** active\n"
    else:
        text += "**Template mode**: Set HF_TOKEN for model-based answers\n"
    
    # Operating mode
    text += f"\n---\n### Operating Mode\n\n"
    text += f"**{settings.get_mode_description()}**\n"
    
    # Example queries
    text += "\n---\n### Suggested Queries\n\n"
    text += "Try these example questions:\n"
    text += "- What causes bone loss in microgravity?\n"
    text += "- How does space radiation affect DNA?\n"
    text += "- What countermeasures exist for muscle atrophy?\n"
    
    return text


# ---------------------------------------------------------------------------
# Custom CSS (enhanced for accessibility)
# ---------------------------------------------------------------------------

CUSTOM_CSS = """
@import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500&family=IBM+Plex+Sans:wght@400;500;600&family=IBM+Plex+Serif:wght@500;600;700&display=swap');

:root {
    --bg-canvas:     #f7f6f2;
    --bg-surface:    #ffffff;
    --bg-subtle:     #efede7;
    --border:        #dfdCD4;
    --border-strong: #c8c3b8;
    --accent:        #0b3d91;
    --accent-hover:  #082d6b;
    --accent-tint:   #eef3fb;
    --text-primary:  #16181d;
    --text-secondary:#4b5563;
    --text-muted:    #6b7280;
    --status-ok-bg:  #ecfdf5;
    --status-ok-fg:  #166534;
    --status-ok-bd:  #bbf7d0;
    --status-warn-bg:#fffbeb;
    --status-warn-fg:#92400e;
    --status-warn-bd:#fde68a;
    --font-sans:     'IBM Plex Sans', -apple-system, BlinkMacSystemFont, sans-serif;
    --font-serif:    'IBM Plex Serif', Georgia, serif;
    --font-mono:     'IBM Plex Mono', ui-monospace, monospace;
}

*:focus-visible {
    outline: 2px solid var(--accent) !important;
    outline-offset: 2px !important;
}

body, .gradio-container {
    background: var(--bg-canvas) !important;
    color: var(--text-primary) !important;
    font-family: var(--font-sans) !important;
}

/* ===== Editorial Masthead ===== */
.masthead {
    display: flex;
    justify-content: space-between;
    align-items: flex-end;
    flex-wrap: wrap;
    gap: 16px;
    padding: 18px 0 14px 0;
    border-bottom: 1px solid var(--border-strong);
    margin-bottom: 12px;
}

.masthead-title {
    font-family: var(--font-serif) !important;
    font-size: 1.85rem;
    font-weight: 700;
    letter-spacing: -0.02em;
    color: var(--text-primary);
    margin: 0 0 4px 0;
    line-height: 1.15;
}

.masthead-subtitle {
    font-size: 0.92rem;
    color: var(--text-secondary);
    margin: 0;
}

/* ===== Status Strip ===== */
.status-bar {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    padding: 4px 0 10px 0;
    align-items: center;
}

.badge {
    display: inline-flex;
    align-items: center;
    padding: 3px 9px;
    border-radius: 4px;
    font-family: var(--font-mono);
    font-size: 0.74rem;
    font-weight: 500;
    border: 1px solid var(--border);
    background: var(--bg-surface);
    color: var(--text-secondary);
}

.badge-green  { background: var(--status-ok-bg);   border-color: var(--status-ok-bd);   color: var(--status-ok-fg); }
.badge-blue   { background: var(--accent-tint);    border-color: #c7d9f6;               color: var(--accent); }
.badge-purple { background: var(--bg-surface);     border-color: var(--border-strong);  color: var(--text-primary); }
.badge-yellow { background: var(--status-warn-bg); border-color: var(--status-warn-bd); color: var(--status-warn-fg); }
.badge-gray   { background: var(--bg-subtle);      border-color: var(--border);         color: var(--text-muted); }

/* ===== Panels & Containers ===== */
.gr-panel, .gr-box, .gr-form {
    background: var(--bg-surface) !important;
    border-color: var(--border) !important;
    border-radius: 6px !important;
}

/* ===== Tabs ===== */
.tab-nav {
    border-bottom: 1px solid var(--border) !important;
}

.tab-nav button {
    background: transparent !important;
    color: var(--text-secondary) !important;
    border: none !important;
    border-bottom: 2px solid transparent !important;
    font-weight: 500 !important;
    padding: 8px 14px !important;
    transition: color 120ms ease-out, border-color 120ms ease-out !important;
}

.tab-nav button.selected {
    color: var(--accent) !important;
    border-bottom-color: var(--accent) !important;
    font-weight: 600 !important;
}

.tab-nav button:hover:not(.selected) {
    color: var(--text-primary) !important;
}

/* ===== Inputs ===== */
textarea, input[type="text"] {
    background: var(--bg-surface) !important;
    border: 1px solid var(--border-strong) !important;
    color: var(--text-primary) !important;
    border-radius: 4px !important;
    font-size: 0.92rem !important;
}

textarea:focus, input[type="text"]:focus {
    border-color: var(--accent) !important;
}

/* ===== Buttons ===== */
button.primary {
    background: var(--accent) !important;
    border: 1px solid var(--accent) !important;
    color: #ffffff !important;
    font-weight: 600 !important;
    border-radius: 4px !important;
    padding: 9px 18px !important;
    font-size: 0.9rem !important;
    transition: background-color 120ms ease-out !important;
}

button.primary:hover {
    background: var(--accent-hover) !important;
}

button.secondary {
    background: var(--bg-surface) !important;
    border: 1px solid var(--border-strong) !important;
    color: var(--text-primary) !important;
    border-radius: 4px !important;
    font-weight: 500 !important;
    text-align: left !important;
    transition: background-color 120ms ease-out, border-color 120ms ease-out !important;
}

button.secondary:hover {
    background: var(--bg-subtle) !important;
    border-color: var(--text-secondary) !important;
}

/* ===== Chatbot ===== */
.chatbot {
    background: var(--bg-surface) !important;
    border: 1px solid var(--border) !important;
    border-radius: 6px !important;
}

.chatbot .message.bot {
    background: var(--bg-canvas) !important;
    border: 1px solid var(--border) !important;
    border-radius: 4px !important;
    color: var(--text-primary) !important;
}

.chatbot .message.user {
    background: var(--accent-tint) !important;
    border: 1px solid #c7d9f6 !important;
    border-radius: 4px !important;
    color: var(--text-primary) !important;
}

/* ===== Markdown & Evidence ===== */
.prose, .markdown {
    color: var(--text-primary) !important;
    line-height: 1.6 !important;
}

.prose h2, .markdown h2, .prose h3, .markdown h3 {
    font-family: var(--font-serif) !important;
    color: var(--text-primary) !important;
    font-weight: 600 !important;
}

.prose h4, .markdown h4 {
    color: var(--accent) !important;
    font-weight: 600 !important;
}

.prose code, .markdown code {
    font-family: var(--font-mono) !important;
    background: var(--bg-subtle) !important;
    color: var(--text-primary) !important;
    border-radius: 3px !important;
    padding: 1px 5px !important;
    font-size: 0.84em !important;
}

.prose blockquote, .markdown blockquote {
    border-left: 2px solid var(--border-strong) !important;
    color: var(--text-secondary) !important;
    background: var(--bg-canvas) !important;
    padding: 6px 12px !important;
    margin: 6px 0 !important;
}

.prose a, .markdown a {
    color: var(--accent) !important;
    text-decoration: underline !important;
    text-underline-offset: 2px !important;
}

/* ===== Mobile Responsive ===== */
@media (max-width: 768px) {
    .masthead {
        padding: 12px 0;
    }
    .masthead-title {
        font-size: 1.5rem;
    }
}

/* ===== Accessibility: Skip Link ===== */
.skip-link {
    position: absolute;
    top: -40px;
    left: 0;
    background: var(--accent);
    color: #ffffff;
    padding: 8px 16px;
    border-radius: 0 0 4px 0;
    z-index: 100;
}

.skip-link:focus {
    top: 0;
}
"""


# ---------------------------------------------------------------------------
# Example queries
# ---------------------------------------------------------------------------

EXAMPLE_QUERIES = [
    "What causes bone loss in space?",
    "How does microgravity affect the cardiovascular system?",
    "What countermeasures exist for muscle atrophy during spaceflight?",
    "Describe the effects of space radiation on DNA repair",
    "How does spaceflight affect the immune system?",
    "What is the role of oxidative stress in space biology?",
]


# ---------------------------------------------------------------------------
# About content
# ---------------------------------------------------------------------------

ABOUT_CONTENT = """
## About BodhiRAG

BodhiRAG is an open research assistant for NASA space-biology and biomedical literature. It helps researchers move from natural-language questions to verifiable answers traceable to specific passages and graph relationships.

### How It Works

1. **Ask a question**: Enter your research question in natural language
2. **Choose a mode**: Select Auto, Literature, Relationships, or Both
3. **Review evidence**: See which sources contributed to the answer with direct PMC linkouts
4. **Explore relationships**: Visualize connections in the knowledge graph (via Neo4j or in-memory NetworkX engine)

### Retrieval Modes

| Mode | Description |
|:---|:---|
| **Auto** | Router dynamically selects the best evidence path based on your question |
| **Literature** | Search publication passages using IBM Granite 30M dense semantic embeddings |
| **Relationships** | Explore entities and causal mechanisms via the knowledge graph |
| **Both** | Combine literature and graph relationships for comprehensive synthesis |

### Technology

- **Knowledge Graph**: Neo4j AuraDB with seamless in-memory NetworkX fallback for relationship traversals
- **Vector Store**: ChromaDB with IBM Granite 384-dimensional embeddings (pre-seeded with NASA PMC corpus)
- **Answer Synthesis**: Qwen-3.5-9B-Instruct via Hugging Face Inference API with citations
- **Data**: Curated NASA PubMed Central space biology publications

### Operating Modes

This instance is running in **{mode}** mode.

### Credits

Built for **NASA Space Apps Challenge 2025**: *Build a Space Biology Knowledge Engine*
"""


# ---------------------------------------------------------------------------
# Gradio UI (with mode selector)
# ---------------------------------------------------------------------------

with gr.Blocks(
    title="BodhiRAG: NASA Space Biology Knowledge Engine",
    css=CUSTOM_CSS,
    theme=gr.themes.Base(
        primary_hue=gr.themes.colors.blue,
        neutral_hue=gr.themes.colors.stone,
        font=[gr.themes.GoogleFont("IBM Plex Sans"), "system-ui", "sans-serif"],
        font_mono=[gr.themes.GoogleFont("IBM Plex Mono"), "ui-monospace", "monospace"],
    ).set(
        body_background_fill="#f7f6f2",
        body_text_color="#16181d",
        block_background_fill="#ffffff",
        block_border_color="#dfdcd4",
        input_background_fill="#ffffff",
        button_primary_background_fill="#0b3d91",
        button_primary_background_fill_hover="#082d6b",
        button_primary_text_color="#ffffff",
    ),
) as demo:

    # Skip link for accessibility
    gr.HTML('<a href="#query-input" class="skip-link">Skip to main content</a>')
    
    # Editorial Masthead
    gr.HTML("""
    <header class="masthead">
        <div>
            <h1 class="masthead-title">BodhiRAG</h1>
            <p class="masthead-subtitle">NASA Space Biology Literature &amp; Knowledge Graph Archive</p>
        </div>
    </header>
    """)

    # Status Bar
    status_html = gr.HTML(value="<div class='status-bar'>Checking services...</div>")

    # Tabs
    with gr.Tabs() as tabs:

        # Tab 1: Ask
        with gr.Tab("Ask BodhiRAG", id="query_tab"):
            with gr.Row(equal_height=False):

                # Left column - controls
                with gr.Column(scale=1, min_width=280):
                    gr.Markdown("### Ask a Question")
                    
                    query_input = gr.Textbox(
                        label="Your Question",
                        placeholder="e.g., What causes bone loss in microgravity?",
                        lines=3,
                        max_lines=6,
                        elem_id="query-input",
                    )
                    
                    # Mode selector (replaces raw toggles)
                    gr.Markdown("### Retrieval Mode")
                    mode_selector = gr.Radio(
                        choices=["Auto", "Literature", "Relationships", "Both"],
                        value="Auto",
                        label="Select how to search the knowledge base",
                        info="Auto chooses the best path for your question",
                    )
                    
                    # Advanced settings (disclosure)
                    with gr.Accordion("Advanced retrieval settings", open=False):
                        advanced_kg = gr.Checkbox(
                            label="Enable Knowledge Graph",
                            value=True,
                            info="Use relationship-based reasoning"
                        )
                        advanced_vector = gr.Checkbox(
                            label="Enable Vector Search",
                            value=True,
                            info="Use semantic similarity search"
                        )
                        max_results = gr.Slider(
                            minimum=3,
                            maximum=10,
                            value=5,
                            step=1,
                            label="Maximum results",
                        )
                    
                    with gr.Row():
                        submit_btn = gr.Button("Ask BodhiRAG", variant="primary", scale=3)
                        clear_btn = gr.Button("Clear", variant="secondary", scale=1)
                    
                    gr.Markdown("---")
                    gr.Markdown("### Curated Research Scenarios")
                    
                    with gr.Column():
                        for example in EXAMPLE_QUERIES:
                            ex_btn = gr.Button(
                                example,
                                variant="secondary",
                                size="sm",
                            )
                            ex_btn.click(
                                fn=lambda q=example: q,
                                outputs=query_input,
                            )

                # Right column - results
                with gr.Column(scale=2):
                    chatbot = gr.Chatbot(
                        label="BodhiRAG Answers",
                        height=400,
                        show_copy_button=True,
                        bubble_full_width=False,
                    )
                    
                    stats_display = gr.Markdown(
                        value="*Submit a query to see retrieval statistics.*",
                    )

            # Evidence panel
            with gr.Row():
                with gr.Column(scale=1):
                    source_display = gr.Markdown(
                        value="*Sources and evidence will appear here after a query.*",
                        label="Evidence",
                    )
                with gr.Column(scale=1):
                    kg_plot = gr.Plot(
                        label="Knowledge Graph",
                        show_label=True,
                    )
            
            # Graph path disclosure
            with gr.Accordion("Graph paths (text)", open=False):
                graph_path_text = gr.Markdown(
                    value="*Graph paths will appear here after a query.*"
                )

            # State
            chat_history = gr.State([])

            # Event handlers
            submit_btn.click(
                fn=query_bodhirag,
                inputs=[query_input, mode_selector, chat_history, advanced_kg, advanced_vector, max_results],
                outputs=[chatbot, chat_history, source_display, kg_plot, stats_display, graph_path_text],
            )

            query_input.submit(
                fn=query_bodhirag,
                inputs=[query_input, mode_selector, chat_history, advanced_kg, advanced_vector, max_results],
                outputs=[chatbot, chat_history, source_display, kg_plot, stats_display, graph_path_text],
            )

            def clear_chat():
                return [], [], "*Sources will appear here after a query.*", None, "*Submit a query to see retrieval statistics.*", "*Graph paths will appear here.*"

            clear_btn.click(
                fn=clear_chat,
                outputs=[chatbot, chat_history, source_display, kg_plot, stats_display, graph_path_text],
            )

        # Tab 2: Explore (renamed from Statistics)
        with gr.Tab("Explore the Corpus", id="explore_tab"):
            gr.Markdown("## Explore the Corpus\n\nDiscover what's in the knowledge base and find example queries.")
            
            with gr.Row():
                refresh_btn = gr.Button("Refresh Statistics", variant="secondary")
            
            explore_md = gr.Markdown(value="*Click Refresh to load corpus information.*")
            
            refresh_btn.click(fn=get_explore_stats, outputs=explore_md)
            demo.load(fn=get_explore_stats, outputs=explore_md)

        # Tab 3: Data Pipeline (maintainer only)
        with gr.Tab("Data Pipeline", id="pipeline_tab"):
            if settings.is_maintainer_mode():
                gr.Markdown("""
                ## Corpus Ingestion Pipeline
                
                Process NASA publications from PubMed Central to build the knowledge base.
                
                **Warning:** This modifies the shared corpus. Only run in maintainer mode.
                """)

                with gr.Row():
                    with gr.Column(scale=1):
                        csv_upload = gr.File(
                            label="Upload Publications CSV",
                            file_types=[".csv"],
                            type="filepath",
                        )
                        
                        max_docs_slider = gr.Slider(
                            minimum=1,
                            maximum=100,
                            value=10,
                            step=1,
                            label="Max Documents",
                        )

                        pipeline_btn = gr.Button("Run Pipeline", variant="primary")

                    with gr.Column(scale=1):
                        gr.Markdown("""
                        ### CSV Format
                        
                        Required columns:
                        - **Title**: publication title
                        - **Link**: PMC URL
                        
                        ### Estimates
                        - 15-60 seconds per document
                        - 10 docs ≈ 5-10 minutes
                        
                        ### Optional: Neo4j
                        
                        Set these secrets for Knowledge Graph:
                        ```
                        NEO4J_URI
                        NEO4J_USERNAME
                        NEO4J_PASSWORD
                        ```
                        """)

                pipeline_output = gr.Markdown(value="*Pipeline output will appear here.*")
                
                pipeline_btn.click(
                    fn=run_pipeline_with_preflight,
                    inputs=[max_docs_slider, csv_upload],
                    outputs=pipeline_output,
                )
            else:
                gr.Markdown("""
                ## Data Pipeline
                
                ⚠️ **Ingestion is disabled in this mode.**
                
                The data pipeline is only available in **Maintainer Mode** to prevent 
                concurrent uploads from contaminating a shared public corpus.
                
                To enable corpus builds, set:
                ```
                OPERATING_MODE=maintainer_ingest
                ```
                
                For query-only access, use the **Ask BodhiRAG** tab.
                """)

        # Tab 4: About
        with gr.Tab("About", id="about_tab"):
            about_content_filled = ABOUT_CONTENT.format(
                mode=settings.get_mode_description()
            )
            gr.Markdown(about_content_filled)

    # Load status on startup
    def load_status():
        v_ok, g_ok, gen_ok, v_count, g_count, model = get_connection_status()
        return format_status_html_user_facing(v_ok, g_ok, gen_ok, v_count, g_count, model)

    demo.load(fn=load_status, outputs=status_html)


# ---------------------------------------------------------------------------
# Launch
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    logger.info(f"Starting BodhiRAG in {settings.operating_mode.value} mode")
    demo.launch(
        server_name="0.0.0.0",
        server_port=int(os.getenv("PORT", 7860)),
        show_error=True,
    )
