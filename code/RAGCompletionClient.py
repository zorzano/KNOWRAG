"""Shared chat completion validation and bounded retries for experiments and judges."""
import time

from RAGLLMTrace import trace_request, trace_response


class CompletionRefusalError(RuntimeError):
    """A refusal must not be retried as an empty response."""


def request_completion(client, *, logger, max_attempts=5, retry_delay=60, **payload):
    for attempt in range(1, max_attempts + 1):
        try:
            trace_request(logger, payload, attempt)
            response = client.chat.completions.create(**payload)
            trace_response(logger, response, attempt)
            error = getattr(response, 'error', None)
            if error:
                # Provider errors can arrive in a successful HTTP response (e.g. 504).
                raise RuntimeError(f'Provider completion error: {error}')
            choices = getattr(response, 'choices', None)
            choice = choices[0] if choices else None
            message = getattr(choice, 'message', None)
            if (getattr(choice, 'finish_reason', None) == 'content_filter'
                    or getattr(message, 'refusal', None)):
                raise CompletionRefusalError('LLM refused completion; consult the log.')
            content = getattr(message, 'content', None)
            if not isinstance(content, str) or not content.strip():
                raise RuntimeError('LLM returned no non-empty text completion')
            return response
        except CompletionRefusalError:
            raise
        except Exception:
            if attempt == max_attempts:
                logger.exception('LLM request failed after %s attempts', max_attempts)
                raise
            logger.warning('LLM request failed: attempt=%s/%s; retrying',
                           attempt, max_attempts, exc_info=True)
            if retry_delay:
                time.sleep(retry_delay)
    raise ValueError('max_attempts must be positive')
