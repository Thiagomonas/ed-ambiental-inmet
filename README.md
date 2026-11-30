## Repositório de dados, scripts e resultados do artigo **"Pobreza de dados climáticos e exclusão digital 2.0: previsões e alertas de eventos extremos nos municípios do Pará"** (disciplina *Informática e Sociedade*, 2026).

O projeto analisa as falhas na cadeia da informação climática no estado do Pará (**observação → previsão → comunicação**), avaliando como a baixa densidade de estações meteorológicas afeta o desempenho de modelos numéricos (ECMWF IFS) e de inteligência artificial (ECMWF AIFS) na previsão de eventos extremos.


## Estrutura de Arquivos e Diretórios

```text
ed-ambiental-inmet/
├── densidade_estacoes.py                       # Calcula densidade espacial entre estações
├── modelo_regressao.py                         # Executa os modelos de regressão de efeitos mistos
├── inmet_2026/                                 # Dados observacionais brutos (INMET - 32 estações)
├── inmet_2026_com_densidade/                   # Dados observacionais enriquecidos com métricas espaciais
├── previsoes_open_meteo/                       # Séries temporais de previsões retrospectivas (IFS e AIFS)
├── comparacao_previsoes_estacoes/              # Verificação (Obs × Previsão) e resultados consolidados
│   ├── script_comparacao.py                    # Script de verificação entre observado e previsto
│   ├── resultado_comparacao_ifs.csv            # Métricas de desempenho do modelo IFS
│   └── resultado_comparacao_aifs.csv           # Métricas de desempenho do modelo AIFS
├── modelo/                                     # Saídas estatísticas e gráficos diagnósticos (H1 e H2)
└── README.md

```

### Detalhamento dos Arquivos

#### 1. Scripts Disponíveis

* **`densidade_estacoes.py`**: Lê as coordenadas geográficas (latitude e longitude) do cabeçalho dos arquivos CSV do INMET, calcula a distância geodésica entre todas as estações e insere métricas de isolamento espacial no cabeçalho de novos arquivos.
* **`comparacao_previsoes_estacoes/script_comparacao.py`**: Cruza as observações horárias das estações do INMET com as previsões retrospectivas da Open-Meteo, gerando os arquivos de métricas de desempenho (`resultado_comparacao_ifs.csv` e `resultado_comparacao_aifs.csv`).
* **`modelo_regressao.py`**: Consolida os resultados de verificação e os metadados espaciais das estações para ajustar os modelos de regressão de efeitos mistos (Hipóteses H1 e H2), salvando tabelas de coeficientes, testes espaciais e gráficos de diagnóstico na pasta `modelo/`.

#### 2. Pastas de Dados e Resultados

* **`inmet_2026/`**: Arquivos `.csv` horários brutos coletados junto ao INMET para as 32 estações meteorológicas automáticas do Pará referentes ao ano de 2026 (um arquivo por estação). As primeiras linhas contêm metadados da estação (nome, código WMO, latitude, longitude, altitude e data de fundação).
* **`inmet_2026_com_densidade/`**: Espelho da pasta `inmet_2026/`, contendo os mesmos registros horários, mas com linhas adicionais inseridas no cabeçalho de metadados de cada estação:
* `DENSIDADE_100KM`: Quantidade de estações vizinhas em um raio de 100 km.
* `DENSIDADE_150KM`: Quantidade de estações vizinhas em um raio de 150 km.
* `DENSIDADE_300KM`: Quantidade de estações vizinhas em um raio de 300 km.
* `DIST_MIN_KM`: Distância em quilômetros até a estação meteorológica mais próxima.


* **`previsoes_open_meteo/`**: Previsões meteorológicas retrospectivas extraídas da *Previous Runs API* da Open-Meteo para as coordenadas de cada estação, subdivididas por modelo (`ifs/` e `aifs/`) e organizadas por horizontes de previsão de 1, 2 e 3 dias.
* **`comparacao_previsoes_estacoes/`**: Além do script `script_comparacao.py`, armazena as tabelas consolidadas de avaliação preditiva (`resultado_comparacao_ifs.csv` e `resultado_comparacao_aifs.csv`). Cada linha cruza uma estação, um modelo e um horizonte de previsão, apresentando:
* **MAE** (Erro Médio Absoluto) para temperatura e precipitação.
* **POD** (Probabilidade de Detecção), **FAR** (Taxa de Falso Alarme) e **ETS** (*Equitable Threat Score*) para eventos de chuva forte.


* **`modelo/`**: Reúne as saídas estatísticas e gráficas geradas pelo `modelo_regressao.py`:
* `dados_consolidados.csv`: Base final unificada utilizada na modelagem.
* `coeficientes_h1_h2.csv`: Estimativas dos parâmetros, erros-padrão e p-valores das regressões.
* `moran.csv`: Resultados do teste *I de Moran* para autocorrelação espacial dos resíduos.
* `sensibilidade.csv`: Testes de robustez variando filtros amostrais e especificações do modelo.
* **Gráficos de diagnóstico**: Imagens (Q-Q plots e gráficos de resíduos vs. valores ajustados) para validação dos pressupostos estatísticos.



---

## Como Executar

### 1. Pré-requisitos e Instalação

Certifique-se de ter o **Python 3.8+** instalado. Clone o repositório e instale as dependências necessárias:

```bash
git clone [https://github.com/Thiagomonas/ed-ambiental-inmet.git](https://github.com/Thiagomonas/ed-ambiental-inmet.git)
cd ed-ambiental-inmet

# Dependências principais
pip install pandas numpy statsmodels scipy matplotlib requests

# Dependências opcionais (para testes de autocorrelação espacial - I de Moran)
pip install libpysal esda

```

### 2. Pipeline de Execução

Execute os scripts a partir da raiz do repositório seguindo a ordem abaixo:

#### Etapa 1: Calcular densidade espacial das estações

Gera os arquivos enriquecidos em `inmet_2026_com_densidade/` a partir dos dados brutos em `inmet_2026/`:

```bash
python densidade_estacoes.py inmet_2026/ inmet_2026_com_densidade/

```

#### Etapa 2: Download das previsões retrospectivas *(etapa opcional — dados já incluídos)*

As séries da Open-Meteo já estão salvas em `previsoes_open_meteo/`. Caso deseje coletar novamente via script auxiliar (`script_download_previsoes.py`, não versionado):

```bash
# Modelo numérico tradicional (IFS)
python script_download_previsoes.py \
    --inmet-dir inmet_2026_com_densidade/ \
    --saida-dir previsoes_open_meteo/ifs/ \
    --inicio 2026-01-01 --fim 2026-10-31 \
    --modelo ecmwf_ifs025

# Modelo baseado em IA (AIFS)
python script_download_previsoes.py \
    --inmet-dir inmet_2026_com_densidade/ \
    --saida-dir previsoes_open_meteo/aifs/ \
    --inicio 2026-01-01 --fim 2026-10-31 \
    --modelo ecmwf_aifs025_single

```

#### Etapa 3: Verificar previsões contra observações

Executa a avaliação de erro e detecção de extremos para os modelos IFS e AIFS:

```bash
# Verificação IFS
python comparacao_previsoes_estacoes/script_comparacao.py \
    --inmet-dir inmet_2026_com_densidade/ \
    --forecast-dir previsoes_open_meteo/ifs/ \
    --saida comparacao_previsoes_estacoes/resultado_comparacao_ifs.csv

# Verificação AIFS
python comparacao_previsoes_estacoes/script_comparacao.py \
    --inmet-dir inmet_2026_com_densidade/ \
    --forecast-dir previsoes_open_meteo/aifs/ \
    --saida comparacao_previsoes_estacoes/resultado_comparacao_aifs.csv

```

#### Etapa 4: Rodar a regressão de efeitos mistos

Ajusta os modelos estatísticos e gera os resultados e gráficos na pasta `modelo/`:

```bash
python modelo/modelo_regressao.py \
    --ifs comparacao_previsoes_estacoes/resultado_comparacao_ifs.csv \
    --aifs comparacao_previsoes_estacoes/resultado_comparacao_aifs.csv \
    --inmet-dir ./inmet_2026_com_densidade \
    --saida-dir ./modelo

```

---

## Fontes de Dados Externas

* **Observações Meteorológicas:** [INMET — Dados Históricos](https://portal.inmet.gov.br/dadoshistoricos) e [Catálogo de Estações](https://apitempo.inmet.gov.br/estacoes/T).
* **Previsões Retrospectivas:** [Open-Meteo — Previous Runs API](https://open-meteo.com/en/docs/previous-runs-api).
* **Infraestrutura de Telecomunicações:** [Anatel — Painel Meu Município / IBC](https://www.anatel.gov.br/dadosabertos/paineis_de_dados/meu_municipio/) (cobertura 4G/5G).
* **Histórico de Desastres:** [MIDR — Atlas Digital de Desastres no Brasil](https://atlasdigital.mdr.gov.br).

---

```

```
