from dishka import Provider, Scope, provide

from services.accounts import AccountService
from services.call_metrics import ModelCallRecorder
from services.chat_storage import ChatStorage
from services.conversation import ConversationService


class ServiceProvider(Provider):
    accounts = provide(AccountService, scope=Scope.REQUEST)
    chats = provide(ChatStorage, scope=Scope.REQUEST)
    recorder = provide(ModelCallRecorder, scope=Scope.APP)
    conversation = provide(ConversationService, scope=Scope.REQUEST)
