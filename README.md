# Note da Lu — comparador racional de notebooks

Aplicação em **Python + Streamlit** para comparar notebooks, definir requisitos mínimos, ponderar o que importa e chegar a um ranking explicado — com cada nota rastreável até a especificação que a originou.

## Páginas

| Página | Para quê |
|---|---|
| **Início** | Recomendação (ou o motivo de não haver uma), custos completos, estados de elegibilidade, roteiro em 5 passos e o ranking atual. |
| **Comparar** | Ficha lado a lado com a nota de cada linha (✎ manual, ≈ estimativa ou referência, ? ausente); aba **Duelo** decompõe a diferença entre dois notebooks em pontos exatos (a soma das barras é a diferença dos totais). |
| **Pesos** | Perfil (duplicar, salvar, renomear, restaurar, excluir), **O que importa** (grupos de 0 a 100, % efetivo, pontos máximos, impacto nos três primeiros), **Ajuste fino** (um grupo por vez, pesos locais de 0 a 10 com rótulos, % final, regra, exemplo de ganho e fonte), **Preferências** (metas, faixas, tabelas, curvas e referências de preço, com prévia antes de aplicar) e **Comparar perfis**. |
| **Notas** | Mapa de calor com intervalo e origem de cada nota; ajuste manual por perfil ou geral, com simulação antes de gravar, volta à regra automática e histórico. |
| **Ranking** | Recomendação × líder técnico, liderança incerta, empates, pódio, pontos por grupo com intervalo do total, tabela completa, robustez entre os 8 perfis e custo-benefício (só custos completos). |
| **Resumo** | Detalhe por notebook: estado, custo, intervalo, cobertura, origem do peso, o que confirmar primeiro e a tabela item a item (peso local, peso final, nota, intervalo, pontos, origem). |
| **Equipamentos** | Tabela editável, preços e custos (frete, custos indispensáveis, descontos), cadastro completo, backup, exportação no formato anterior e restauração. |

O menu lateral traz o **perfil** (o mesmo seletor da página Pesos), os **notebooks em análise** e os **Requisitos mínimos**, que só existem ali: custo total máximo, RAM, teto de RAM, padrões DDR aceitos, SSD, peso, tela, recarga pelo USB‑C (qualquer ou adequada), RJ‑45, monitores externos (quantidade, modo de conexão aceito, tela interna ligada), ABNT2, teclado numérico, condição (somente novo), sistema e licença, garantia mínima.

## Modelo de decisão v2

Código: `notedalu/model.py` (sem Streamlit). Versões: modelo `2.0`, curvas `2.0-2026.12`, formato do estado `3`.

**Notas absolutas.** Cada item vira nota de 0 a 10 por curvas (pares valor → nota, interpolação linear, limitadas às pontas) ou tabelas de preferência. Nenhuma nota depende do mínimo, do máximo ou da média da seleção: incluir ou tirar um notebook não muda a nota dos demais. Curvas e tabelas são editáveis por perfil (Pesos › Preferências).

**Incerteza explícita.** Cada nota é um intervalo [mín, máx] com projeção central. Dado ausente vale [0, 10], projeção 5; alternativas na ficha (“220 ou 250 nits”) viram o intervalo entre a pior e a melhor; estimativas por modelo têm tolerância declarada (CPU ±15%, GPU ±30%). O total também tem intervalo, e a **cobertura** mostra quanto do peso está apoiado em dados confirmados.

**Pesos em dois níveis.**

```
W_i     = (G_g / ΣG dos grupos ativos) × (p_i / Σp do grupo)
pontos_i = 10 × W_i × nota_i            total = Σ pontos_i (0 a 100)
técnica  = 10 × Σ_{i≠preço} W_i × nota_i / (1 − W_preço)
```

Item com peso 0, suspenso ou a configurar sai do grupo; grupo sem item efetivo sai da conta (com aviso). Itens já garantidos por um requisito (RJ‑45, ABNT2, teclado numérico, sistema com licença de fábrica, RAM futura coberta pela RAM mínima etc.) ficam **suspensos**, com contribuição zero e a mensagem “Já exigido em Requisitos mínimos”; a suspensão é decidida por regras, nunca pelos dados da amostra.

**Preço.** Custo = preço + frete + custos indispensáveis − descontos confirmados. Nota = 10 − 5 × (custo − A) ÷ (B − A), limitada a 0–10, com referências A (nota 10) e B (nota 5) definidas pelo usuário (há sugestão pelos percentis 25 e 75 da base, que só vale após confirmar). Sem A e B, o preço fica fora da conta. Custo incompleto concorre, mas não pode ser recomendado.

**Elegibilidade em três estados.** *Atende*, *A confirmar* (falta comprovar algo exigido) e *Não atende*. Nota manual nunca comprova requisito.

**Ordem e recomendação.** Estado, depois total; empates exatos são desfeitos por cobertura, menor custo completo e ID estável. A recomendação é o primeiro apto com custo completo; o líder técnico aparece quando é outro. *Liderança incerta* sinaliza que o pior caso do 1º fica abaixo do melhor caso de outro apto.

**Perfis prontos (8).** Equilibrado, Escritório com dois monitores, Custo-benefício, Mobilidade, Trabalho / produtividade, Desempenho, Tela e multimídia, Expansão / longevidade. São propostas iniciais de preferência, não resultados empíricos. O perfil Escritório sugere requisitos (2 monitores, 16 GB, 512 GB, Windows) que só valem se o usuário clicar em aplicar: trocar de perfil nunca altera os requisitos.

**Notas manuais** são gravadas por versão do modelo, perfil (ou todos), equipamento (ID) e critério, com histórico. Editar a especificação de origem descarta a nota manual dependente (registrada no histórico).

## Migração do formato anterior

Ao abrir um estado salvo pelo app anterior (formato 2, pesos de 0 a 10 por critério):

1. o arquivo antigo é copiado ao lado, uma vez por conteúdo, antes da primeira gravação no formato novo: `estado.v2-backup-<hash>.json`;
2. o estado é convertido (idempotente: migrar de novo não muda nada), mas o **ranking anterior continua valendo**: a página **Migração** reproduz o ranking v1, mostra a conversão dos pesos (critérios mantidos e os que mudaram de significado, que só herdam o peso se marcados) e a prévia no v2;
3. o modelo v2 só passa a valer com **Adotar o modelo v2**. Notas manuais de preço e de critérios que mudaram de significado não migram e ficam no histórico.

**Para reverter:** baixe *Exportar no formato anterior (v2)* (Equipamentos › Backup ou página Migração) e restaure-o numa versão anterior do app, ou recoloque o arquivo `estado.v2-backup-….json` como `estado.json` e volte ao commit anterior. O formato antigo não guarda perfis v2, requisitos novos nem notas manuais por perfil.

## Persistência e backup

- As alterações são **salvas automaticamente** em `NOTEDALU_DATA_DIR/estado.json` (padrão `.data/`). Sessões abertas em paralelo se sincronizam ao interagir.
- Se o arquivo não puder ser lido, o app abre a base padrão em **somente leitura** e não grava nada por cima.
- `NOTEDALU_PERSIST=0` desliga a gravação em disco (tudo fica só na sessão).
- O menu lateral avisa quando o diretório de dados parece efêmero (Railway sem volume, `/tmp`).
- **Equipamentos › Backup** baixa e restaura o JSON completo (aceita também o formato anterior e a lista antiga de notebooks) e volta à base embutida.

## Executar localmente

```bash
pip install -r requirements.txt
streamlit run app.py
```

Testes:

```bash
pip install pytest
python -m pytest -q
```

## Deploy no Railway

O projeto inclui `Dockerfile`, `start.sh` e `railway.json`.

1. **Deploy from GitHub Repo** → selecione `fmaximiano/notedalu`;
2. deixe **Custom Start Command** vazio;
3. gere um domínio em **Networking**;
4. para os dados sobreviverem a redeploys, crie um **Volume** montado em `/app/.data` (sem volume, o arquivo se perde a cada redeploy — mantenha um backup JSON).

O container usa automaticamente a porta `$PORT`.

## Estrutura

```
app.py                  interface Streamlit (páginas, gráficos, estado)
notedalu/data.py        base inicial de notebooks e grupos de especificações
notedalu/model.py       modelo de decisão v2: curvas, tabelas, critérios, perfis, requisitos, ranking (sem Streamlit)
notedalu/migration.py   migração do estado (formato 2 → 3), conversão de pesos, ranking v1 e exportação no formato anterior
notedalu/editing.py     edição pela tabela e registro de notas manuais com histórico
notedalu/scoring.py     leitura das fichas e motor v1 (mantido para reproduzir o ranking anterior)
notedalu/storage.py     persistência em disco, cópia do arquivo antigo e formato de backup
notedalu/ui/            sistema visual: tokens.css (fonte única de cores e fontes), base.css, app.css
tests/                  testes do modelo de decisão e testes de fumaça da interface
```

Links de anúncios e fontes técnicas de cada notebook ficam na ficha (grupo *Compra* e *Observações e fontes*). Preços não vêm cadastrados: informe-os em **Equipamentos**, aba **Preços e custos**.
