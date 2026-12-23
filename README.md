# AI Control Overlay

Moldura esmeralda para Windows que avisa quando uma automação usa o mouse. Ajuda a evitar que você mova o mouse ou digite no meio de uma tarefa.

![Moldura esmeralda com o aviso IA usando o mouse e o indicador IA no Adobe Premiere Pro, com a prévia da sequência ocultada](docs/images/overlay.png)

A borda e o aviso aparecem em todos os monitores e permitem clicar através deles.

- **Verde:** a IA está usando o mouse, ou uma integração ligou o aviso.
- **Verde mais fraco:** a IA parou há mais de dois segundos e pode voltar a agir. A moldura some oito segundos após o último evento.
- **Âmbar:** você mexeu no mouse enquanto a IA o usava.

O aviso automático aparece quando o Windows sinaliza um evento de mouse simulado, inclusive por macros e acesso remoto. Teclas simuladas e tarefas em segundo plano sem uso do mouse não o acionam. A moldura não identifica o autor da ação nem bloqueia o controle do PC.

A moldura não aparece em prints nem em gravações de tela, para não cobrir o que a IA precisa ver. Para capturá-la, encerre o serviço com `python ai_overlay.py quit` e inicie de novo com `python ai_overlay.py daemon --capturable`. Com os efeitos de animação do Windows desligados, ela não pulsa.

## Como usar

Use Python 3.10 ou superior para Windows. Execute `iniciar_overlay.bat` para iniciar em segundo plano. Para iniciar a cada login, crie um atalho para esse arquivo em `shell:startup`.

Para testar no PowerShell, abra a pasta do projeto e execute

```powershell
python ai_overlay.py on --label "Teste" --timeout 5
python ai_overlay.py status
```

Use `python ai_overlay.py off` para desligar o aviso manual ou `python ai_overlay.py quit` para encerrar o serviço. Para executar os testes, use `python test_ai_overlay.py`.

## Integração com agentes e MCP

O aviso automático depende da marca de mouse simulado do Windows. Ações por API ou mudanças de posição do cursor sem essa marca podem passar despercebidas. O POST em `/control` apenas consulta o estado. Integrações como o CAMS Studio podem ativar um aviso explícito por `/on` durante o uso do Premiere via MCP.

## Privacidade

O detector verifica se cada evento de mouse é simulado ou físico, sem ler teclas nem coordenadas. A moldura consulta a posição atual do cursor para desenhar o indicador. Não grava teclas nem histórico de movimentos.

A API escuta em `127.0.0.1:17429` sem autenticação. Outros processos locais podem consultar o rótulo, acionar o aviso ou encerrar o serviço. Evite dados privados nos rótulos e não exponha a porta na rede.
