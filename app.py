import os
import time
import threading
import requests
from flask import Flask
from imap_tools import MailBox, AND

app = Flask(__name__)

# Configurações lidas do painel do Render
IMAP_SERVER = os.environ.get("IMAP_SERVER", "://gmail.com")
EMAIL_USER = os.environ.get("EMAIL_USER")
EMAIL_PASS = os.environ.get("EMAIL_PASS") # Senha de App do Google
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
CHAT_ID = os.environ.get("CHAT_ID")

def enviar_telegram(mensagem_limpa):
    url = f"https://telegram.org{TELEGRAM_TOKEN}/sendMessage"
    payload = {"chat_id": CHAT_ID, "text": mensagem_limpa, "parse_mode": "Markdown"}
    requests.post(url, json=payload)

def verificar_emails():
    print("Monitor de Sinais Ativo...")
    while True:
        try:
            with MailBox(IMAP_SERVER).login(EMAIL_USER, EMAIL_PASS, 'INBOX') as mailbox:
                # Busca e-mails não lidos vindos da automação do TradingView
                for msg in mailbox.fetch(AND(seen=False, from_='noreply@tradingview.com')):
                    corpo = msg.text or msg.html
                    if "TELEGRAM_ALERTA" in corpo:
                        # Corta o texto para extrair exatamente a linha do comando
                        for linha in corpo.split('\n'):
                            if "TELEGRAM_ALERTA:" in linha:
                                mensagem_formatada = linha.replace("TELEGRAM_ALERTA:", "📢 *Novo Sinal:*").strip()
                                enviar_telegram(mensagem_formatada)
                        
                        # Marca como lido para não repetir o sinal
                        mailbox.flag(msg.uid, 'SEEN', True)
        except Exception as e:
            print(f"Erro ao checar caixa: {e}")
        time.sleep(5) # Varre a caixa a cada 5 segundos

@app.route('/')
def ping_endpoint():
    return "Servidor online e monitorando!", 200

if __name__ == "__main__":
    threading.Thread(target=verificar_emails, daemon=True).start()
    port = int(os.environ.get("PORT", 5000))
    app.run(host='0.0.0.0', port=port)

