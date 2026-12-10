


# 1. Formula il problema in modo rigoroso (prima di tutto)

Prima della codifica, la definizione del target è ciò che decide il 90% del risultato:

$$y_t = \mathbb{1}\!\left[ \frac{C_{t+1}-C_t}{C_t} > \tau \right]$$

- Con $\tau = 0$ ottieni $P(\text{rialzo})$ ≈ 50% quasi sempre, e in crypto con fee/slippage realistici (2×taker fee ≈ 0.1–0.2%) il tuo edge sparisce.
- Meglio: $\tau$ = soglia netta dei costi, oppure target a 3 classi, oppure predire il **return normalizzato** (regressione) e trasformarlo in probabilità.
- **1h è quasi tutto rumore/microstruttura**; **1d ha più rapporti segnale/rumore ma pochissimi campioni** (~365/anno/coppia). Con 3 anni e 20 coppie hai ~22k candele giornaliere: ancora poco per deep learning → conviene **raggruppare molte coppie in un unico dataset** (multi-asset), non addestrare per singola coin.

---

# 2. L'idea "grafico → immagine": cosa dice la letteratura (e quanto è efficace)

La tua intuizione **non è nuova** ed è ben studiata. Riepilogo delle fonti più pertinenti:

| Lavoro | Cosa fa | Risultato / efficacia |
|---|---|---|
| **Jiang, Kelly, Xiu — "(Re-)Imag(in)ing Price Trends"**, *Journal of Finance*, 2023 ([PDF Yale](https://economics.yale.edu/research/re-imagining-price-trends), [SSRN 3756587](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=3756587), doi 10.1111/jofi.13268) | CNN su **immagini di prezzo** (non candele "belle": **matrici di rendimenti normalizzati** come heatmap, multi-canale: volume, medie mobili, ecc.), finestra ~45 giorni, predizione a 5–20 giorni | **Il riferimento più solido**: segnale OOS robusto, portafogli long-short decile con Sharpe elevati. Il valore viene da reversal/momentum, **non da magia**. Prova che l'approccio "chart-as-image" funziona *se l'encoding è ingegnerizzato* |
| **Haggett — "Visual Chart Representations for Cryptocurrency Regime Prediction"**, arXiv [2605.00875](https://arxiv.org/abs/2605.00875) (2026) | Confronta **candele grezze vs Gramian Angular Field vs GAF multi-canale**, 5 configurazioni, CNN/ResNet18/EfficientNet/ViT, BTC/ETH/S&P, 2018–2024 | Una **CNN semplice a 4 layer su candele grezze** fa **0.892 AUC-ROC**, batte i modelli pre-addestrati grandi. **Rappresentazioni semplici > complesse**; transfer learning +4–16%. ⚠️ È classificazione di *regime*, task più facile della direzione della prossima candela |
| **Duong et al. — "Market Strength Prediction with CNNs on Candlestick Chart Images"**, arXiv [2501.12239](https://arxiv.org/abs/2501.12239) (2025) | CNN su **immagini di candele** pure, + pattern rilevati con YOLOv8, su stock/crypto/forex | Accuratezza **~0.70**, **sotto i modelli time-series**; **i pattern candlestick "hard-coded" non aggiungono nulla** rispetto alle immagini grezze. Conclusione: dal puro "shape" visivo si estrae poco |
| **Zhang, Zohren, Roberts — DeepLOB**, IEEE TSP 2019, arXiv [1808.03668](https://arxiv.org/abs/1808.03668) | CNN+LSTM sui **dati numerici grezzi** del limit order book | Accuratezza OOS molto alta e *stabile*, generalizza ad altri strumenti. È qui che le CNN in finanza rendono davvero — ma su microstruttura, non su candele disegnate |
| **Wang & Oates (2015)** — GAF / MTF / imaging time series | Trasforma serie in immagini (Gramian Angular Field, Markov Transition Field, tiled CNN) | Buoni risultati su *benchmark UCR* (segnale forte); su finanza il segnale è molto più debole |
| **Financial Innovation 2020** — "Encoding candlesticks as images…" ([doi](https://doi.org/10.1186/s40854-020-00187-0)) | Candele codificate come immagini per classificazione di pattern | Risultati decenti *sui pattern noti*, generalizzazione discutibile |

### Verdetto sull'efficacia
- La direzione della **prossima candela** in crypto: AUC tipicamente **0.52–0.60** (1d), spesso ~0.50–0.53 a 1h → edge reale ma *piccolo*, spesso mangiato dai costi.
- Numeri apparentemente alti (0.89) si riferiscono a **regime classification**, non a "guadagno sì/no".
- L'approccio immagine **funziona meglio** quando l'encoding è una *matrice di rendimenti normalizzati multi-canale* (Jiang et al.), **non** quando è un disegno di candele con colori/assi.

---

# 3. Alternative di codifica (menù completo)

## A) Codifica "immagine" (tensore 2D/3D) — alternative ai candlestick
1. **Return-matrix heatmap (stile Jiang/Kelly/Xiu)** ← la più promettente. Griglia *lookback × orizzonte* con rendimenti normalizzati; canali extra = volume, volatilità, indicatori.
2. **Gramian Angular Field** (GASF/GADF) — codifica le *correlazioni temporali* in una matrice $N\times N$; $[-1,1]$ per costruzione → già normalizzata. ⚠️ $O(N^2)$: per $N=100$ hai 10k pixel.
3. **Markov Transition Field (MTF)** — matrice di probabilità di transizione tra bin di quantili (è, in un certo senso, il cugino "2D" della tua idea di lettere).
4. **Recurrence Plot / recurrence matrix** — $R(i,j)=\Theta(\varepsilon-\|\vec x_i-\vec x_j\|)$; ottima per dati brevi e non stazionari.
5. **STFT / scalogramma wavelet (CWT)** — spettrogramma tempo-frequenza.
6. **Multi-canale**: un canale per timeframe (1h, 4h, 1d) o per indicatore → la rete impara la fusione da sola.

> Libreria pronta: **`pyts`** (`pyts.image.GramianAngularField`, `MarkovTransitionField`, `RecurrencePlot`).

## B) Codifica nativa sequenziale (spesso **migliore** e più economica)
- **1D-CNN / TCN** direttamente su OHLCV (nessuna perdita da rasterizzazione).
- **LSTM/GRU**, **Transformer** (vedi *Momentum Transformer*, arXiv [2112.08534](https://arxiv.org/abs/2112.08534)).
- **Multi-timeframe**: un encoder per TF + fusione (concat / cross-attention) → è esattamente il tuo obiettivo "analizzare le serie separate *e* correlate".
- **N-BEATS / TFT** per serie finanziarie.

## C) Via "feature engineering + alberi" (baseline obbligatoria)
- Feature: rendimenti a vari orizzonti, ATR, RSI, volume z-score, distanza da medie, skew/kurt, feature multi-TF → **LightGBM/XGBoost**.
- **Regola d'oro**: questa baseline va battuta, altrimenti la CNN non aggiunge valore. Nella pratica batte spesso le CNN su OHLCV.

## D) Via simbolica/discreta (la tua idea di lettere + alternative consolidate)
- **SAX (Symbolic Aggregate approXimation)** — *è la versione "giusta" della tua idea*: z-normalizzazione per finestra + breakpoint da quantili gaussiani (bin equiprobabili) + riduzione PAA. Poi **n-gram / motif discovery / HMM** (Lin et al., 2007; SAX-VSM).
- **VQ-VAE / vector quantization**: impara *da sé* l'alfabeto ottimale invece di fissarlo a mano.
- **Tokenization + Transformer**: candela → token, poi modello linguistico sui token.

---

# 4. Normalizzazione: il punto critico (e dove si sbaglia)

- **Normalizza per-finestra**, non globalmente, altrimenti il modello impara i livelli di prezzo (non stazionari). Opzioni: z-score *dentro la finestra*, min-max, log-return, scaling per ATR/volatilità.
- **Volume**: ha coda pesante e non è limitato → **log(volume)** e poi z-score rolling. Un clamp $\pm R$ sul volume non ha senso.
- **Causalità**: ogni statistica di normalizzazione deve usare **solo il passato** (niente look-ahead). Questo è il bug #1 nei progetti come il tuo.
- **Immagini**: risoluzione fissa, **niente assi/label/griglie/colormap variabile**, stessa scala Y tra campioni. Colori = canali, non decorazione.
- **Cross-sectional normalization**: a parità di timestamp, normalizza le feature *tra tutte le coin* (rank/z-score sull'universo). È ciò che rende comparabili le "forme" e aumenta molto i campioni utili.
- Nota: normalizzare per-finestra **distrugge** le info di livello/gap → se ti servono (es. gap di apertura), mettile in un **canale separato**.

---

# 5. Pipeline consigliata

```mermaid
flowchart LR
  A[OHLCV 1h/4h/1d<br/>Bitget candles/historyCandles] --> B[Pulizia + allineamento temporale]
  B --> C[Normalizzazione causale<br/>log-ret, z-score per finestra, ATR]
  C --> D{Encoding}
  D -->|canale 1| E[Return-matrix heatmap]
  D -->|canale 2| F[GAF / MTF]
  D -->|canale 3| G[log-volume z-score]
  D -->|ramo seq| H[1D-CNN / TCN su OHLCV]
  E & F & G & H --> I[Fusione<br/>concat / attention]
  I --> J[Head: sigmoid P·up next candle]
  J --> K[Backtest NETTO di fee+slippage<br/>walk-forward purged]
```

Ordine di esecuzione pratico:
1. **Baseline LightGBM** su feature → AUC di riferimento.
2. **1D-CNN/TCN** su OHLCV multi-TF (di solito già batte l'immagine).
3. **Versione immagine** (return-matrix multi-canale + GAF) → confronta AUC; tieni solo se aggiunge.
4. **SAX/lettere** come canale interpretabile a parte.

---

# 6. Difetti e trappole del tuo sistema (anche quelli che uccidono i backtest)

1. **Look-ahead / leakage**: normalizzazione globale, scaler fittato su tutto il dataset, split casuale → AUC gonfiata e inutile. Usa **purged/embargoed walk-forward CV** (López de Prado).
2. **Autocorrelazione e label overlapping**: candele consecutive condividono informazione → campioni non indipendenti.
3. **Non-stazionarietà / regime shift**: un modello addestrato nel bull 2021 crolla nel bear 2022. Serve retraining rolling + feature robuste.
4. **Costi di transazione**: un edge di 0.3% a 1h viene annullato da ~0.2% di round-trip. **Backtest sempre netto**.
5. **Squilibrio di classi e metrica sbagliata**: non usare *accuracy*; usa **AUC, log-loss, calibrazione, precision@k**, e verifica che $P(\text{up})$ sia calibrata (Platt/isotonic).
6. **Multiple testing**: provando 100 varianti di encoding/rete, qualcuna sembrerà profittevole per caso. Correggi (Bonferroni/FDR) e valida su periodo *hold-out* mai visto.
7. **Il tuo encoding lettere butta informazione**: 5 lettere = ~$5\log_2 N$ bit per candela. Con $N=10$ sono ~16 bit, ma **OHLC sono fortemente correlati** ($H\ge\max(O,C)$, $L\le\min(O,C)$) → gran parte dell'alfabeto è ridondante/vuoto.
8. **Esplosione dei pattern**: l'alfabeto di parole a 5 lettere su $N$ simboli ha $N^5$ combinazioni (con $N{=}10$ → 100k). I conteggi n-gram degenerano; servono pruning e test di significatività contro la *base rate*.
9. **Allineamento multi-TF**: 1h e 1d hanno timestamp diversi e lunghezze diverse → serve ri-allineamento/aggregazione esplicita, altrimenti confronti mele con pere.
10. **Perdita dalla rasterizzazione**: comprimi 5 numeri in pixel e poi chiedi alla CNN di re-imparare la geometria che potevi darle direttamente → la **1D-CNN sui numeri raw** è often paritetica o migliore e più economica.
11. **Bias di sopravvivenza**: analizzare solo coin ancora quotate gonfia i risultati.
12. **Rischio operativo crypto**: liquidità, funding, delisting, rischio exchange.

---

# 7. Analisi specifica della tua codifica a lettere (seconda parte del file)

```text
X = int((clamp(valore, -R, +R) - R) / 2R) / N   → 0..N-1
```

**La formula è sbagliata** (due errori):
- il segno: dopo il clamp di $v\in[-R,R]$ va **`+R`**, non `-R` (altrimenti $v=-R\to -2R/2R=-1$);
- la divisione: si deve **moltiplicare per N**, non dividere.

Corretta:

$$X=\left\lfloor \frac{\operatorname{clamp}(v,-R,R)+R}{2R}\cdot N \right\rfloor,\qquad X\in\{0,\dots,N-1\}$$

poi con $\text{clip}(X,0,N-1)$ per gestire $v=+R$ (che darebbe $N$).

**Altri difetti del metodo a lettere:**

| Difetto | Perché | Fix |
|---|---|---|
| Bin **uniformi** | I rendimenti sono a coda pesante/curtosi alta → con bin uniformi quasi tutto finisce nei bin centrali, alfabeto povero | **Bin equiprobabili** (quantili), come fa SAX |
| **Nessuna z-normalizzazione per finestra** | La stessa "lettera" indica cose diverse in regimi di volatilità diversi | z-score per finestra prima di discretizzare (cuore di SAX) |
| **Volume con `±R`** | Il volume non è limitato né simmetrico | `log(volume)` → z-score rolling → poi discretizza |
| **OHLC ridondanti** | $H\ge\max(O,C)$, $L\le\min(O,C)$: 5 lettere non sono indipendenti | Codifica *derivate*: corpo $(C-O)/(H-L)$, upper/lower shadow, direzione → ~3 numeri più informativi |
| **`R` fisso** | Va tematizzato sulla volatilità | $R$ proporzionale ad ATR/σ rolling |
| **Motif senza validazione** | Con 100k pattern trovi "schemi" casuali | Test di significatività vs base rate + FDR + OOS rigoroso |
| **TF multipli non allineati** | lunghezze/timestamp diversi | ri-allineamento esplicito o encoder separati per TF |

**Verdetto**: l'idea a lettere **è legittima** — è essenzialmente **SAX + n-gram** — ed è ottima come canale *interpretabile* (dizionario di motivi + regole leggibili). Ma **da sola butta via informazione** e, se non la z-normalizzi e non usi bin equiprobabili, è strettamente peggiore di SAX. Il valore pratico sta nell'usarla come **feature aggiuntiva** accanto a feature numeriche e a un encoder neurale, non come unica rappresentazione.

---

# 8. Riassunto operativo

| Approccio | Segnale atteso | Costo | Verdetto |
|---|---|---|---|
| Candele disegnate → CNN | basso (~0.55–0.70 acc) | medio | ⚠️ funziona ma delude vs time-series |
| **Return-matrix multi-canale → CNN** (Jiang et al.) | **migliore** | medio | ✅ il modo giusto di fare "immagini" |
| GAF / MTF / RP | medio | alto ($O(N^2)$) | 🟡 utile come *canale*, non da solo |
| **1D-CNN/TCN su OHLCV multi-TF** | buono | basso | ✅ default consigliato |
| LightGBM su feature | buono | molto basso | ✅ **baseline da battere** |
| Lettere / SAX + n-gram | basso | basso | 🟡 canale interpretabile, non la spina dorsale |
| DeepLOB-style su LOB | alto | alto (serve book data) | ✅ se hai dati di microstruttura |

**In sintesi**: la tua idea "grafico come immagine" è supportata dalla ricerca, ma le versioni che funzionano davvero (Jiang/Kelly/Xiu) usano **matrici di rendimenti normalizzati multi-canale**, non disegni di candele; i lavori con candele "pittoriche" danno risultati modesti (~0.70) e inferiori ai modelli time-series. La normalizzazione **causale e per-finestra** è il fattore più importante; i killer reali sono **leakage, costi di transazione e non-stazionarietà**. Parti da una baseline LightGBM + 1D-CNN multi-timeframe, poi aggiungi i canali immagine (return-matrix + GAF) e tieni solo ciò che migliora l'AUC OOS *netta di costi*; usa il metodo a lettere (corretto e in versione SAX con bin equiprobabili) come canale interpretabile separato.

Se vuoi, posso approfondire uno di questi punti — es. l'encoding esatto "return-matrix" di Jiang et al., l'implementazione `pyts` del GAF, o lo schema di validazione walk-forward purged da usare qui nel repo `bitget`.

---

# 9. APPROFONDIMENTO — L'approccio con più garanzie: "(Re-)Imag(in)ing Price Trends"

> Jiang, Kelly, Xiu — *The Journal of Finance*, 78(6): 3193–3249, dic. 2023. doi 10.1111/jofi.13268
> Abstract ufficiale (Yale): *"Our predictor data are **stock-level price charts**, allowing us to extract the most predictive price patterns using machine learning image analysis techniques. These patterns differ significantly from commonly analyzed trend signals, yield more accurate return predictions, enable more profitable investment strategies, and demonstrate robustness across specifications. Remarkably, they exhibit **context independence**, as short-term patterns perform well on longer time scales, and patterns learned from U.S. stocks prove effective in international markets."*

## 9.1 Correzione a quanto scritto sopra ⚠️

Nel §2/§8 avevo descritto la tecnica JKK come "matrici di rendimenti normalizzati / heatmap". **Non è così.** La replica di terze parti (commit `Reed2006/-Re-imaging-the-price-trend`, e il PDF della NUS) mostra che JKK costruiscono **vere immagini di grafici di prezzo**: barre OHLC, **medie mobili** e **barre di volume**, renderizzate a risoluzione fissa (**~64×60 px**), **senza assi, tick, label o titoli**.

➡️ Quindi la **tua idea originale è più vicina di quanto pensassi**: la differenza tra "funziona" e "non funziona" non è *immagine vs matrice*, ma **come si normalizza e come si rende**. Questo è il cuore dell'approfondimento.

## 9.2 Encoding esatto (ricostruito da paper + replica)

Per ogni coppia (asset $i$, data $t$):

| Passo | Scelta di JKK | Note |
|---|---|---|
| Finestra lookback | $W \in \{5, 20, 60\}$ **giorni** | multi-scala → testato anche 5/60 |
| Cosa disegnare | path **OHLC** + **medie mobili** + **barre di volume** | 3 "famiglie" di informazione |
| Normalizzazione | **per-finestra**, scale-invariante | è la chiave della *context independence* |
| Risoluzione | fissa (~64×60), costante train/test | no anti-aliasing variabile |
| Assi/label/griglie | **assenti** | il modello deve vedere *solo la forma* |
| Canali | prezzo + volume (+ MA) | il volume è un canale separato, non "sporcato" nel prezzo |

Normalizzazione tipica del path (min–max dentro la finestra):

$$p'_{t,k}=\frac{p_{t-k}-\min_{W}p}{\max_{W}p-\min_{W}p}\in[0,1],\qquad k=0,\dots,W-1$$

**Attenzione**: il min–max **distrugge l'ampiezza/volatilità**. JKK lo compensano: nei test, le varianti migliori **conservano l'informazione di scala in un canale dedicato** (es. un canale costante = volatilità realizzata, o il valore assoluto di un punto di riferimento). → *Regola pratica: 3 canali = prezzo normalizzato, volume log-normalizzato z-scored, "livello di scala/volatilità".*

## 9.3 Target, loss, valutazione

- **Orizzonte $H \in \{20, 60\}$ giorni** (anche 5) → **non** la candela successiva.
- **Classificazione** del segno del rendimento futuro, loss **cross-entropy**.
- Accuratezza direzionale **~53%** (vs 50% base) — piccola in valore assoluto, **grande in termini economici**.
- La valutazione vera è **portafoglio decile long–short** (H–L), non l'accuratezza.

> 🔑 **Lezione per il tuo sistema**: predire a **orizzonte più lungo (3–20 giorni)** funziona molto meglio del "guadagno la candela dopo". Allunga l'orizzonte e valuta con un ranking decile.

## 9.4 Architettura (Fig. 7 del paper)

- **3 ConvBlock + testa fully-connected** → rete **piccola** (poca capacità = buona generalizzazione).
- Optimizer **Adam, lr ≈ 1e-5**, **BatchNorm**, **Dropout**, **early stopping**.
- Coerente con Haggett (arXiv 2605.00875): *modelli semplici battono quelli grandi* su dati finanziari.

## 9.5 Risultati (e la loro lettura onesta)

| Metrica | Valore | Caveat |
|---|---|---|
| Accuracy direzionale | ~52.6–53% | replica terza parte: 0.523 / 0.516 / 0.532 |
| H–L Sharpe | ~**2.4** (mensile), ~**7.2** (settimanale) | ⚠️ **lordo di costi** |
| Turnover | alto, simile a **short-term reversal** | costo reale significativo |
| Trasferimento US → 26 mercati | Sharpe **+0.4** | robustezza cross-market |
| Trasferimento cross-frequenza | pattern daily → monthly/quarterly funzionano | *context independence* |

**Replica terza parte** (repo GitHub): US 20d→20d accuracy ~0.526 e H–L mensile cumulato robusto ✔️, **ma** modello US applicato alla Cina → accuracy **0.499** (nessun edge) ❌, mentre un modello addestrato **localmente** sulla Cina arriva a 0.589 / spread H–L ~7.5%.

➡️ **Conclusione critica**: i pattern **non sono universali**; la "market structure" conta. **Non assumere** che i pattern appresi su azioni USA valgano per crypto: **addestra su crypto**.

## 9.6 Perché funziona (meccanica)

1. La **normalizzazione per-finestra** rende i pattern **scale-invarianti** → riusabili su asset/epoche/frequenze diverse (spiega la context independence).
2. La CNN vede **forma e relazioni** (drawdown/run-up, compressione, breakout, forme di volume) e **ignora il livello** di prezzo.
3. Gran parte del segnale è **reversal/momentum di breve catturato in modo flessibile**, più alcuni pattern non ovvi.
4. La **cross-sectionalità** (ranking decile) rende il segnale **robusto** e comparabile tra asset → è ciò che trasforma il 53% in Sharpe alto.
5. **Transfer learning** e piccola capacità aiutano su dataset piccoli.

## 9.7 Adattamento al tuo repo `bitget` (ricetta concreta)

**Dati** (hai già tutto): `bitget/v3/market_api.py::candles` / `historyCandles` (storico), WS `candle1h`/`candle1d` (streaming).

1. **Universo**: ~100–300 coppie USDT liquide (filtra volume/quote) → hai abbastanza cross-section per il trucco decile.
2. **Timeframe**: 1d con $W=20/60$; 1h con $W=48/120$.
3. **Renderer** (deterministico, identico train/test): per ogni (coppia, $t$) renderizza immagine multi-canale:
   - canale 1 = percorso prezzo **normalizzato per-finestra** (riempie il frame);
   - canale 2 = `log(volume)` z-score per-finestra;
   - canale 3 = **scala/volatilità** (ATR/σ rolling) per non perdere l'informazione di ampiezza.
4. **Multi-timeframe**: **due tower** (1h e 1d) → concatena gli embedding → testa di classificazione (realizza il tuo obiettivo "serie separate *e* correlate").
5. **Label cross-sectional** (il pezzo decisivo):
   $$y_{i,t}=\mathbb{1}\!\left[ r^{H}_{i,t} > \operatorname{median}_j\!\left(r^{H}_{j,t}\right) \right]$$
   cioè "questa coin batterà la mediana dell'universo nei prossimi $H$?" (oppure decili → ranking). È questo che dà robustezza e Sharpe.
6. **Training**: pooled multi-asset, **walk-forward** (es. train 2019–2022 → test 2023 → roll 2020–2023 → test 2024 …), BatchNorm/Dropout/early stopping, Adam lr piccolo.
7. **Backtest netto**: decile long–short, **sottrai 2×taker fee + slippage**, vincolo di turnover e liquidità. Confronta con baseline.
8. **Baseline da battere**: LightGBM su feature numeriche (stesse finestre/orizzonti) → se la CNN non batte, la CNN non serve.

Pseudocodice del renderer (il crux del metodo):

```python
# per ogni (coin, t): finestra W barre -> immagine HxWx C normalizzata
w = df.iloc[t-W+1 : t+1]                      # SOLO passato (causalità!)
p = (w["close"].to_numpy() - w["close"].min()) / (w["close"].max() - w["close"].min() + 1e-9)
v = zscore(np.log1p(w["volume"].to_numpy()))  # z-score dentro la finestra
s = np.full_like(p, atr(w) / w["close"].mean())  # canale scala/volatilità
img = np.stack([p, v, s], axis=-1)            # (W, 3) -> rasterizzato a HxWxC fisso, niente assi
```

## 9.8 Trappole specifiche di *questo* approccio

1. **Sharpe lordo ≠ Sharpe netto**: turnover alto (tipo reversal) → i costi mangiano molto. Backtest **sempre netto**.
2. **Rendering = hyperparameter**: provando 50 varianti di rendering trovi quella "buona" per caso → **FDR/Bonferroni** + hold-out intoccato.
3. **Market structure**: il transfer USA→Cina è **fallito** nella replica → **addestra su crypto**, non importare pattern azionari.
4. **Look-ahead nella normalizzazione**: min/max/z-score devono usare **solo** la finestra passata.
5. **Cross-section vs singola coin**: senza universo e senza label cross-sectional perdi gran parte del vantaggio.
6. **Bias di sopravvivenza/delisting**: includi anche coppie delistate.
7. **Rendering non deterministico** (anti-aliasing/resize diversi) → il modello impara artefatti, non pattern.

## 9.9 Perché è "quello con più garanzie" (checklist di fiducia)

- ✅ **Peer-reviewed** in una rivista top-3 di finanza (*Journal of Finance*).
- ✅ **OOS lungo**: train 1993–2000 → test **2001–2019** (~19 anni fuori campione).
- ✅ **Significatività economica** (decile L/S), non solo statistica.
- ✅ **Robustezza** a specifiche diverse, frequenze diverse, **26 mercati internazionali**.
- ✅ **Replicato da terzi** (repo GitHub, risultati coerenti).
- ✅ **Interpretabile** (mappe di salienza / Grad-CAM: vedi quali pixel guidano la previsione).
- ⚠️ Ma: **lordo di costi**, **equity USA**, horizon lungo → va **ri-validato su crypto** prima di operare.

**Piano minimo operativo**: (1) pipeline dati da `market_api.candles` → (2) renderer §9.7 → (3) label cross-sectional → (4) baseline LightGBM → (5) CNN 3-block → (6) walk-forward → (7) decile L/S **netto** → (8) tieni solo se batte la baseline in modo statisticamente significativo.
