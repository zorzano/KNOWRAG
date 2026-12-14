"""Application LLM traces, without enabling SDK/transport credential logging."""
import json
import logging

TRACE = 5
logging.addLevelName(TRACE, 'TRACE')


def configure_trace_logging(filename, level='INFO'):
    logging.basicConfig(filename=filename, level=TRACE if level == 'TRACE' else level)
    # Trace application payloads only, never SDK clients, headers or credentials.
    for name in ('openai', 'httpx', 'httpcore', 'neo4j', 'urllib3'):
        logging.getLogger(name).setLevel(logging.WARNING)


def trace_request(logger, request, attempt):
    logger.log(TRACE, 'LLM INPUT attempt=%s %s', attempt,
               json.dumps(request, ensure_ascii=False, default=str))


def trace_response(logger, response, attempt):
    if not logger.isEnabledFor(TRACE):
        return
    if hasattr(response, 'model_dump_json'):
        payload = response.model_dump_json()
    else:
        payload = repr(response)
    logger.log(TRACE, 'LLM OUTPUT attempt=%s %s', attempt, payload)
