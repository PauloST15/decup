# Decup — guia de uso (português)

O Decup faz a primeira seleção das fotos de um trabalho: separa as melhores, junta as repetidas, marca desfocadas e olhos fechados. Você revisa rápido pelo teclado e manda tudo para o Lightroom. Roda inteiro no seu computador.
**Os RAW nunca são alterados, movidos ou apagados.**

Instalação e requisitos: veja o [README.md](README.md) (Windows 10/11, Python 3.12, placa NVIDIA recomendada).

## 1. Abrir

- Dê dois cliques no atalho **Decup** (criado pelo `criar_atalho.ps1`) ou rode `.venv\Scripts\pythonw.exe decup.pyw`.
- A janela abre em poucos segundos. Clicando de novo, ele só traz a janela que já está aberta.
- Para fechar, feche a janela. O Decup se desliga sozinho 1 minuto depois, para liberar memória e placa de vídeo. Se uma análise estiver rodando, ele espera ela terminar.

## 2. Escolher a pasta

1. Na tela inicial, em **Pasta das fotos**, clique em **Procurar…** (ou cole o caminho).
2. Trabalhos abertos antes aparecem em **Recentes**.

O Decup guarda o que precisa em `Trabalho\Decup`, na pasta `Trabalho` mais próxima acima das fotos. Se não existir uma pasta `Trabalho`, ele cria `_Decup` ao lado das fotos.

## 3. Analisar

- Clique em **Analisar**. A barra mostra o andamento; dá para **Cancelar análise**.
- Tempo medido: cerca de 3 minutos para ~800 RAW numa RTX 4070 Ti. Quando termina, a grade abre sozinha.
- Pode fechar a janela durante a análise: ela continua.

## 4. O que a análise marca

| Categoria | Cor no Lightroom | Estrelas | Palavra-chave |
|---|---|---|---|
| Destaques | Azul | 5 | Highlights |
| Selecionadas | Verde | 4 | Selected |
| Duplicadas | Amarelo | 1 | Duplicates |
| Desfocadas | Vermelho | 1 | Blurred |
| Olhos fechados | Roxo | 1 | Closed Eyes |
| Sem nota | sem cor | 0 | Unrated |

"Duplicadas" são as repetidas de uma rajada que não ficaram como a melhor do grupo; elas continuam na pilha. "Minha seleção" (tecla **D**) é a sua marcação manual.

Como o Decup decide:

- **Cada momento tem pelo menos uma escolhida.** O trabalho é dividido em momentos (mais de 15 s sem foto abre um momento novo), com 1 escolhida por momento (mais 1 a cada 12 fotos) e 1 por rajada longa (5 fotos ou mais). O resto da meta vai pela nota.
- **Fotos quase iguais não ocupam a meta duas vezes.** A mesma pose repetida ou a versão vertical/horizontal da mesma cena só entra se sobrar vaga. Destaques: no máximo 1 da mesma pose por minuto.
- **Olhos fechados** = piscada de verdade. Quem olha para baixo (aliança, papel, celular) não conta. Oração, bênção ou canto é marcado como **olhos fechados de propósito** e não vira defeito.
- **Desfocadas**: o foco é medido em cada rosto, sem se enganar com ISO alto. A foto também é desfocada quando o **foco caiu errado** (assunto principal fora de foco e alguém nítido atrás). Gente desfocada de propósito no primeiro plano, na lateral do quadro, não reprova a foto.
- **Pessoas principais**: o Decup reconhece quem mais aparece na sessão, só dentro do próprio trabalho e sem nome, para dar prioridade a essas pessoas no foco e nos olhos.

## 5. Revisar

Clique em **Revisar fotos**. Modos: **Grade**, **Lupa** (uma foto grande, com o painel dos rostos) e **Comparar** (lado a lado). À esquerda dá para filtrar por categoria, estrelas e cor. Na lupa aparece **por que** a IA decidiu assim.

A tecla **?** mostra todos os atalhos. Os principais:

| Tecla | O que faz |
|---|---|
| 0 a 5 | estrelas |
| 6 7 8 9 - = | cor: vermelho, amarelo, verde, azul, roxo, sem cor |
| X | tira estrela e cor |
| D | Minha seleção |
| R | rejeitar (só marca; nada é apagado) |
| Z | fica com a foto atual e rejeita as outras do grupo |
| S | a foto atual vira a escolhida do grupo no lugar da da IA |
| , e . | duplicada anterior / próxima |
| ; e ' | grupo anterior / próximo |
| Enter ou L | abre a lupa |
| Esc | volta |
| Espaço | zoom |
| F | tela cheia |
| I ou Q | notas dos rostos |
| C | compara (as selecionadas ou o grupo) |
| Setas | navegam (Shift+setas seleciona várias na grade) |
| Ctrl+A / Ctrl+D | seleciona todas / limpa a seleção |
| Ctrl+Z | desfaz |

**Estrelas acompanham a cor:** ao mudar a cor, ou com Z e S, as estrelas passam a ser as da tabela acima. Se você já tinha mudado as estrelas à mão, elas ficam como estavam.

## 6. Meta "Selecionar X%"

No topo, em **Selecionar [25] %**, escolha quantos por cento das fotos ficam como Selecionadas e clique em **Aplicar**. O corte é refeito na hora, sem analisar de novo. Ctrl+Z desfaz.

## 7. Mandar para o Lightroom (XMP)

1. Clique em **Exportar XMP**, confira o resumo e clique em **Gravar XMP**. Um `.xmp` é gravado ao lado de cada RAW, com estrelas, cor e palavra-chave.
   - Se algum momento ficou sem nenhuma foto escolhida, o resumo avisa.
   - Se as fotos já têm categoria de outro programa de seleção (mesmas palavras), o resumo mostra quantas e oferece **substituir**.
   - XMP já existente é mesclado: antes vai uma cópia `.xmp.bak` (nunca apagada) e só estrelas, cor e palavras-chave mudam. Suas palavras-chave nunca são removidas.
   - JPG e DNG ficam de fora (o Lightroom não lê XMP separado para eles).
2. No Lightroom Classic, importe a pasta normalmente: estrelas, cores e palavras-chave já entram marcadas.
3. Fotos que já estavam no catálogo: selecione-as e use **Metadados > Ler metadados dos arquivos**.

Se as cores não aparecerem, use em **Metadados > Conjunto de rótulos de cor** um conjunto com os nomes Red, Yellow, Green, Blue e Purple.

**Copiar escolhidas** copia Destaques, Selecionadas e Minha seleção para outra pasta (nunca para a pasta dos originais). Arquivo diferente com o mesmo nome no destino vira aviso e nunca é substituído.

## 8. Onde ficam as coisas

Na pasta de trabalho (`...\Trabalho\Decup\` ou `_Decup`): `decup.sqlite` (análise, marcações, grupos, pessoas e histórico), `cache\` (prévias, miniaturas e recortes dos rostos) e o registro da análise. Ela só serve ao Decup e pode ser apagada no fim do trabalho. As assinaturas dos rostos são dado biométrico (LGPD): ficam só nessa pasta, nunca saem do computador; apague a pasta quando o trabalho terminar.

Na pasta do app: `estado\decup.log` e `estado\servidor.log` (registros), `estado\edge-perfil` (perfil da janela), `estado\recentes.json` e `models\` (modelos abertos e `MODELOS.json` com origem e licença).

## 9. Se algo der errado

- **Não abre:** veja `estado\decup.log` e `estado\servidor.log`.
- **Reiniciar:** `.venv\Scripts\python.exe decup.pyw --reiniciar` (desligar: `--parar`; ver se está no ar: `--estado`). Com análise rodando, só desliga com `--forcar`.
- **Porta ocupada:** feche o outro programa ou use `--porta 8766`.
- **XMP "somente leitura":** tire o somente leitura do arquivo e exporte de novo.
