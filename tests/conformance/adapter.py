"""Memory ABI test surface. Not imported by production code."""
from __future__ import annotations
from abc import ABC,abstractmethod

class ABIError(Exception):
 def __init__(self,code,message='',native=None):
  super().__init__(message or code);self.code=code;self.native=native

class Adapter(ABC):
 @abstractmethod
 def remember(self,request): ...
 @abstractmethod
 def recall(self,request): ...
 @abstractmethod
 def revalidate(self,request): ...
 @abstractmethod
 def forget(self,request): ...
 @abstractmethod
 def export_data(self,request): ...
 @abstractmethod
 def import_data(self,request): ...
 @abstractmethod
 def capabilities(self): ...
 def observe(self,request):return unsupported('backend inspection extension')
 def close(self):pass

def unsupported(operation):
 raise ABIError('unsupported',f'{operation} is not implemented by this adapter')
