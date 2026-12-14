import logging
from RAGCompletionClient import request_completion

logger = logging.getLogger(__name__)


def request_judge_text(client, **kwargs):
    """Use the common retry policy with the judge's three-attempt budget."""
    response = request_completion(client, logger=logger, max_attempts=3,
                                  retry_delay=0, **kwargs)
    return response.choices[0].message.content
