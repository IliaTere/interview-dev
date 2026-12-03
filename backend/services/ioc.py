from dishka import Provider, Scope, provide

from services.accounts import AccountService
from services.chat_storage import ChatStorage
from services.conversation import ConversationService


class ServiceProvider(Provider):
    accounts = provide(AccountService, scope=Scope.REQUEST)
    chats = provide(ChatStorage, scope=Scope.REQUEST)
    conversations = provide(ConversationService, scope=Scope.REQUEST)
