# AI Control Overlay

Moldura esmeralda para Windows que avisa quando uma automação está usando o computador. Ajuda a evitar que você mova o mouse ou digite no meio de uma tarefa.

![Moldura esmeralda com o aviso Controle automático e o indicador IA no Adobe Premiere Pro, com a prévia da sequência ocultada](docs/images/overlay.png)

A borda aparece em todos os monitores e permite clicar através dela. O Windows identifica entradas simuladas de mouse e teclado, inclusive macros. O aviso dura cinco segundos após a última entrada detectada. A moldura não identifica o autor da ação nem bloqueia o controle do PC.

## Como usar

Use Python 3.10 ou superior para Windows com Tkinter. Execute `iniciar_overlay.bat` para iniciar em segundo plano. Para iniciar a cada login, crie um atalho para esse arquivo em `shell:startup`.

Para testar no PowerShell, abra a pasta do projeto e execute

```powershell
python ai_overlay.py on --label "Teste" --timeout 5
python ai_overlay.py status
```

Use `python ai_overlay.py off` para desligar o aviso manual ou `python ai_overlay.py quit` para encerrar o serviço. Para executar os testes, use `python test_ai_overlay.py`.

## Integração com agentes e MCP

Automações que usam APIs sem simular entradas precisam avisar o serviço. Com ele em execução, envie o comando antes de agir e repita a cada 15 segundos durante a tarefa. O aviso expira em 20 segundos.

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:17429/control -ContentType application/json -Body '{}'
```

## Privacidade

Os detectores verificam a marca de entrada simulada do Windows. A moldura consulta a posição atual do cursor para desenhar o indicador. Não grava teclas nem histórico de movimentos.

A API escuta em `127.0.0.1:17429` sem autenticação. Outros processos locais podem consultar o rótulo, acionar o aviso ou encerrar o serviço. Evite dados privados nos rótulos e não exponha a porta na rede.
