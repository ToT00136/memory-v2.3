# Generated transport operations; wire validation belongs to the service.
import asyncio
from urllib.parse import urlencode
from .types import *
from ._wire import PATHS

class MemoryOperations:
    def remember(self, request: RememberRequest) -> Versioned:
        return self._call(PATHS['remember'], request)
    def recall(self, request: RecallRequest) -> Versioned:
        return self._call(PATHS['recall'], request, preview='retrieval' in request)
    def forget(self, request: ForgetRequest) -> Versioned:
        return self._call(PATHS['forget'], request)
    def revoke(self, request: RevokeRequest) -> Versioned:
        return self._call(PATHS['revoke'], request)
    def revoke_source(self, request: RevokeRequest) -> Versioned:
        return self.revoke(request)
    def working_set(self, request: WorkingSetRequest) -> Versioned:
        return self._call(PATHS['working_set'], request)
    def evidence(self, request: EvidenceRequest) -> Versioned:
        return self._call(PATHS['evidence'], request)
    def source_status(self, request: SourceStatusRequest) -> Versioned:
        return self._call(PATHS['source_status'], request)
    def capabilities(self, scope: Scope) -> Versioned:
        return self._call(PATHS['capabilities'] + '?' + urlencode(scope), method='GET')

class AsyncMemoryOperations:
    async def remember(self, request: RememberRequest) -> Versioned:
        return await asyncio.to_thread(self.sync.remember, request)
    async def recall(self, request: RecallRequest) -> Versioned:
        return await asyncio.to_thread(self.sync.recall, request)
    async def forget(self, request: ForgetRequest) -> Versioned:
        return await asyncio.to_thread(self.sync.forget, request)
    async def revoke(self, request: RevokeRequest) -> Versioned:
        return await asyncio.to_thread(self.sync.revoke, request)
    async def revoke_source(self, request: RevokeRequest) -> Versioned:
        return await self.revoke(request)
    async def working_set(self, request: WorkingSetRequest) -> Versioned:
        return await asyncio.to_thread(self.sync.working_set, request)
    async def evidence(self, request: EvidenceRequest) -> Versioned:
        return await asyncio.to_thread(self.sync.evidence, request)
    async def source_status(self, request: SourceStatusRequest) -> Versioned:
        return await asyncio.to_thread(self.sync.source_status, request)
    async def capabilities(self, scope: Scope) -> Versioned:
        return await asyncio.to_thread(self.sync.capabilities, scope)
