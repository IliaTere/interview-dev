from dishka import Provider, Scope, provide

from services.accounts import AccountService
from services.chat_storage import ChatStorage
from services.conversation import ConversationService
from services.model_calls import ModelCallRecorder


class ServiceProvider(Provider):
    recorder = provide(ModelCallRecorder, scope=Scope.APP)
    accounts = provide(AccountService, scope=Scope.REQUEST)
    chats = provide(ChatStorage, scope=Scope.REQUEST)
    conversations = provide(ConversationService, scope=Scope.REQUEST)
