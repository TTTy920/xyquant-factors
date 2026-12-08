"""客户MCP禁止IP联网，且不读取任何行情账号环境变量。"""
import os,sys
for key in ['RQDATAC_USERNAME','RQDATAC_PASSWORD','FUTURES_CREDENTIALS_FILE','FUTURES_DIVIDEND_NOTEBOOK']:
    os.environ.pop(key,None)
def deny_network(event,args):
    if event in ['socket.getaddrinfo','socket.gethostbyname','socket.gethostbyaddr']:raise PermissionError('客户计算服务禁止联网取数')
    if event in ['socket.connect','socket.bind','socket.sendto','socket.sendmsg'] and args and getattr(args[0],'family',None) in (2,10):
        raise PermissionError('客户计算服务禁止IP联网')
sys.addaudithook(deny_network)
