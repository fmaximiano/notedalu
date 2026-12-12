# Note da Lu — comparador racional de notebooks

Aplicação em **Python + Streamlit** para comparar notebooks, definir requisitos mínimos, ponderar o que importa e chegar a um ranking explicado, com cada nota rastreável até a especificação que a originou.

## Páginas

| Página | Para quê |
|---|---|
| **Início** | Recomendação (ou o motivo de não haver uma), quantos têm preço e atendem aos requisitos, roteiro em 5 passos e o ranking atual. |
| **Comparar** | Ficha lado a lado com a nota de cada linha (✎ manual, ≈ estimativa ou referência, ? ausente, N/D preço ausente); aba **Duelo** decompõe a diferença entre dois notebooks em pontos exatos (a soma das barras é a diferença dos totais). |
| **Pesos** | Perfil (duplicar, salvar, renomear, restaurar, excluir), **O que importa** (grupos de 0 a 100; no grupo Preço, a pergunta “Quanto você valoriza a economia na compra do notebook?”), **Ajuste fino** (pesos locais de 0 a 10, % final, regra, exemplo de ganho e fonte), **Preferências** (metas, faixas, tabelas e curvas, com prévia antes de aplicar) e **Comparar perfis**. |
| **Notas** | Mapa de calor com intervalo e origem de cada nota; nota manual por perfil, equipamento e critério, com simulação antes de gravar e histórico. Em **Avançado**, a referência de preços e a ação “Atualizar referência de preços”. |
| **Ranking** | Recomendação × líder técnico, liderança incerta, empates, pódio, pontos por grupo com intervalo do total, tabela completa, robustez entre os 8 perfis e o gráfico preço × nota técnica. |
| **Resumo** | Detalhe por notebook: estado, preço, intervalo, cobertura, origem do peso, o que confirmar primeiro e a tabela item a item. |
| **Equipamentos** | Tabela editável, aba de preços (preço anunciado e link), cadastro completo e backup. |

O menu lateral traz o **perfil** (o mesmo seletor da página Pesos), os **notebooks em análise** e os **Requisitos mínimos**, que só existem ali: preço máximo, RAM, teto de RAM, padrões DDR aceitos, SSD, peso, tela, recarga pelo USB‑C (qualquer ou adequada), RJ‑45, monitores externos (quantidade, modo de conexão aceito, tela interna ligada e, opcionalmente, resolução e Hz de cada monitor), ABNT2, teclado numérico, condição, sistema e licença, garantia mínima.

## Como a nota é calculada

Código: `notedalu/model.py` (sem Streamlit).

**Notas absolutas.** Cada item vira nota de 0 a 10 por curvas (pares valor → nota, interpolação linear, limitadas às pontas) ou tabelas de preferência. Nenhuma nota depende do mínimo, do máximo ou da média da seleção: incluir ou tirar um notebook não muda a nota dos demais. Curvas e tabelas são editáveis por perfil (Pesos › Preferências).

**Incerteza explícita.** Cada nota é um intervalo [mín, máx] com projeção central. Dado ausente vale [0, 10], projeção 5; alternativas na ficha (“220 ou 250 nits”) viram o intervalo entre a pior e a melhor; estimativas por modelo têm tolerância declarada (CPU ±15%, GPU ±30%). O total também tem intervalo, e a **cobertura** mostra quanto do peso está apoiado em dados confirmados. Exemplo: 20% do peso sem dado e 80% confirmado com nota 8 dão cobertura 80, centro 74 e intervalo de 64 a 84.

**Pesos em dois níveis.**

```
W_i      = (G_g / ΣG dos grupos ativos) × (p_i / Σp do grupo)
pontos_i = 10 × W_i × nota_i            total = Σ pontos_i (0 a 100)
técnica  = 10 × Σ_{i≠preço} W_i × nota_i / (1 − W_preço)
```

Item com peso 0, suspenso ou a configurar sai do grupo; grupo sem item efetivo sai da conta (com aviso). Itens já garantidos por um requisito (RJ‑45, ABNT2, teclado numérico, sistema com licença de fábrica, RAM futura coberta pela RAM mínima, recarga adequada pelo USB‑C, que deixa só os dados no item USB‑C) ficam **suspensos**, com a mensagem “Já exigido em Requisitos mínimos”. Critério com peso cujo dado falta em **toda** a base cadastrada gera aviso e um botão para zerar o peso; isso nunca é decidido pela seleção filtrada.

**Preço.** O único valor de compra é o **preço anunciado** (`Preço atual (R$)`); só valores finitos maiores que zero contam.

```
M          = mediana dos preços válidos de toda a base (par: média dos dois centrais; um preço: ele mesmo)
nota_preço = max(0, min(10, 5 − 5 × log2(P / M)))
```

Metade da referência vale 10, a referência vale 5 e o dobro vale 0 (com M = 4.000: 2.000 → 10; 3.000 → 7,08; 4.000 → 5; 5.000 → 3,39; 8.000 → 0). M considera todos os notebooks cadastrados, inclusive os fora da análise ou que não atendem aos requisitos, e não usa o preço máximo. É calculada uma vez por base, guardada no estado e no backup e compartilhada por perfis, páginas e sessões: não muda ao cadastrar, editar, excluir, filtrar, trocar requisitos, pesos ou perfil, nem ao reiniciar. Só muda com **Notas › Avançado › Atualizar referência de preços**, que nunca grava zero nem apaga uma referência válida. Restaurar um backup usa a referência dele (ou a calcula, se faltar ou for inválida).

Sem preço, a nota de preço fica **N/D** (não vira 5). Com o preço pesando, esses notebooks continuam visíveis com a nota técnica, mas ficam sem nota final, sem posição de compra e fora do pódio. Sem nenhum preço válido na base, a comparação técnica continua disponível e a interface explica por que a ordem de compra está indisponível. Com o peso do preço em 0, a nota final é a técnica. O preço nunca recebe nota manual.

**Elegibilidade em três estados.** *Atende*, *A confirmar* (falta comprovar algo exigido) e *Não atende*, numa única função para todos os requisitos. O preço máximo compara o preço anunciado e aceita igualdade; sem preço, o item fica A confirmar. Nota manual nunca comprova requisito.

**Monitores externos.** Contam só telas independentes confirmadas: imagem duplicada não conta, saída de vídeo sem comprovação de várias telas fica A confirmar, e o modo de conexão aceito (direta, adaptador, dock, DisplayLink) é escolhido no requisito. Se resolução e Hz forem informados, combinação não comprovada fica A confirmar e frequência ou resolução abaixo do exigido não atende. Sem eles, avaliam-se só quantidade e modo de conexão, e a interface avisa que a compatibilidade completa ainda precisa ser verificada.

**Ordem e recomendação.** Estado, depois nota final; empates exatos são desfeitos por cobertura, depois pelo menor preço conhecido (só quando o preço tem peso) e por fim pelo ID estável. A recomendação é o primeiro apto com nota final; o líder técnico aparece quando é outro. *Liderança incerta* sinaliza que o pior caso do 1º fica abaixo do melhor caso de outro apto.

**Perfis prontos (8).** Equilibrado (padrão), Escritório com dois monitores, Custo-benefício, Mobilidade, Trabalho / produtividade, Desempenho, Tela e multimídia, Expansão / longevidade. São propostas iniciais de preferência, não resultados empíricos. O perfil Escritório sugere requisitos (2 monitores independentes, 16 GB, 512 GB, Windows licenciado) que só valem se o usuário clicar em aplicar, e lista o que ainda confirmar (configuração dos monitores, tela interna, acessórios aceitáveis, layout do teclado, condição de compra), sem presumir resolução, Hz, ABNT2, orçamento ou dock.

**Notas manuais** valem para um perfil, um equipamento (ID) e um critério, com histórico. Editar a especificação de origem descarta só as notas manuais que dependiam daquele campo.

## Persistência e backup

- As alterações são **salvas automaticamente** em `NOTEDALU_DATA_DIR/estado.json` (padrão `.data/`). Sessões abertas em paralelo se sincronizam ao interagir.
- Arquivos gravados em formatos antigos são lidos e adaptados automaticamente, sem pedir nada; antes de regravar, o original é copiado intacto ao lado (`estado.v<N>-backup-<hash>.json`). Pesos antigos por critério viram somas por grupo, preservando as proporções internas sem arredondar; critérios sem equivalente ficam com peso 0, e notas manuais de campos que mudaram de sentido não são transferidas.
- Se o arquivo não puder ser lido, o app abre a base padrão em **somente leitura**, não grava nada por cima e não restaura nada sozinho.
- `NOTEDALU_PERSIST=0` desliga a gravação em disco (tudo fica só na sessão).
- O menu lateral avisa quando o diretório de dados parece efêmero (Railway sem volume, `/tmp`).
- **Equipamentos › Backup** baixa e restaura o JSON completo e volta à base embutida.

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
4. para os dados sobreviverem a redeploys, crie um **Volume** montado em `/app/.data` (sem volume, o arquivo se perde a cada redeploy; mantenha um backup JSON).

O container usa automaticamente a porta `$PORT`.

## Estrutura

```
app.py                  interface Streamlit (páginas, gráficos, estado)
notedalu/data.py        base inicial de notebooks e grupos de especificações
notedalu/model.py       modelo de decisão: curvas, tabelas, critérios, perfis, requisitos, preço, ranking (sem Streamlit)
notedalu/estado.py      estado salvo: valores padrão, leitura de formatos antigos e referência de preços
notedalu/editing.py     edição pela tabela e registro de notas manuais com histórico
notedalu/scoring.py     leitura das fichas: texto, números brasileiros, referências de CPU e GPU
notedalu/storage.py     persistência em disco, cópia do arquivo original e formato de backup
notedalu/ui/            sistema visual: tokens.css (fonte única de cores e fontes), base.css, app.css
tests/                  testes do modelo, da leitura de dados, da edição e da interface (dados sintéticos)
```

Links de anúncios e fontes técnicas de cada notebook ficam na ficha (grupos *Compra* e *Observações e fontes*). Preços não vêm cadastrados: informe-os em **Equipamentos**, aba **Preços**.
