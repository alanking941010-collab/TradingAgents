"""Use a process-local endpoint for both LangChain model slots."""

import atexit
import os
import threading

from .base_client import BaseLLMClient
from .openai_client import NormalizedChatOpenAI
from ..finance_policy import read_policy
from ..finance_router import Endpoint, Router

_lock = threading.Lock()
_endpoints = {}


def _endpoint():
    policy = read_policy()
    key = (os.getpid(), policy)
    with _lock:
        if key not in _endpoints:
            endpoint = Endpoint(Router(policy=policy))
            _endpoints[key] = endpoint
            atexit.register(endpoint.close)
        return _endpoints[key]


class FinanceClient(BaseLLMClient):
    def validate_model(self):
        return self.model == read_policy()[0][0][1]

    def get_llm(self):
        if self.base_url or not self.validate_model():
            raise ValueError("Restart with the current shared model policy")
        server = _endpoint()
        kw = {k: v for k, v in self.kwargs.items() if k == "callbacks"}
        return NormalizedChatOpenAI(
            model=self.model,
            api_key=server.token,
            base_url=server.url,
            max_retries=0,
            timeout=server.router.timeout * len(server.router.chain) + 10,
            use_responses_api=False,
            **kw,
        )
