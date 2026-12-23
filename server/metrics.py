# -*- coding: utf-8 -*-
"""
metrics.py - calcula tudo o que o painel mostra a partir das tabelas lidas.

Nada aqui estima numero que nao esta nos arquivos. Quando falta dado (valor investido, por
exemplo), o campo sai como None e entra em "pendencias", com o que a pessoa pode fazer.

Formulas:
  base da alocacao       = soma de valor_brl dos blocos de "allocation_blocks"
  patrimonio total       = soma de valor_brl da atualizacao (snapshot) mais recente
  lucro ate agora        = valor_brl - quantidade x preco_medio
  rendimento observado   = valor na atualizacao mais recente - valor na primeira atualizacao em
                           que o mesmo titulo aparece (titulo com vencimento, sem custo no arquivo)
  lucro de vendas        = valor da venda - quantidade vendida x custo medio das compras registradas
  quanto guardei         = (renda - gastos) / renda
  falta para a meta      = meta x (base - caixa destinado a reserva) - valor da classe
  meses de reserva       = reserva / media de gastos dos ultimos 3 meses fechados
  agenda, por dia e mes  = entrou (recebimentos feitos), saiu (gastos feitos), investido (compras e
                           aplicacoes feitas), resgatado (vendas e resgates feitos), a receber e a
                           pagar (previstos e atrasados com sentido de entrada ou saida)
"""
import math
import unicodedata
from datetime import date, timedelta

TIPOS_PREFIXO = [("LCI", "LCI"), ("LCA", "LCA"), ("CDB", "CDB"), ("TESOURO", "Tesouro Direto"),
                 ("CRI", "CRI"), ("CRA", "CRA"), ("DEBENTURE", "Debênture"), ("CONTA", "Conta"),
                 ("POUPANCA", "Poupança"), ("FUNDO", "Fundo")]


def num(v, default=0.0):
    n = opt(v)
    return default if n is None else n


def opt(v):
    """Numero do arquivo ou None. "nan" e "inf" contam como falta de dado, nao como valor."""
    v = str(v if v is not None else "").strip()
    try:
        n = float(v) if v else None
    except ValueError:
        return None
    return n if n is not None and math.isfinite(n) else None


def _ascii(s):
    return unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().upper()


def tipo_produto(r):
    nome, idx = _ascii(r.get("ativo")).strip(), _ascii(r.get("indexador"))
    for prefixo, rotulo in TIPOS_PREFIXO:
        if nome.startswith(prefixo):
            return rotulo
    if str(r.get("ticker") or "").strip():
        if "ETF" in idx or "ETF" in nome:
            return "ETF"
        if "FII" in idx or _ascii(r.get("classe")) == "IMOVEIS":
            return "FII"
        if "BDR" in idx:
            return "BDR"
        return "Ações"
    if " FI" in nome or "FIC" in nome or "FIA" in nome:
        return "Fundo"
    return "Outros"


def _blocos(rows, cfg):
    base = sum(num(r["valor_brl"]) for r in rows if r["bloco"] in cfg["allocation_blocks"])
    caixa = sum(num(r["valor_brl"]) for r in rows
                if r["bloco"] in cfg["allocation_blocks"] and r["classe"] == cfg["cash_class"])
    reserva = sum(num(r["valor_brl"]) for r in rows if r["bloco"] == cfg["reserve_block"])
    total = sum(num(r["valor_brl"]) for r in rows)
    return {"total": total, "base": base, "caixa": caixa, "investido": base - caixa,
            "reserva": reserva, "fora": total - base - reserva}


def _custo(r):
    q, pm = opt(r.get("quantidade")), opt(r.get("preco_medio"))
    return q * pm if q is not None and pm is not None else None


def _param(params, *termos):
    """Primeiro parametro cujo nome contem todos os termos. Devolve (valor, origem)."""
    for nome, p in params.items():
        n = _ascii(nome)
        if all(t in n for t in termos):
            return p["valor"], p.get("origem")
    return None, None


def _chave_titulo(r):
    return (tipo_produto(r), r.get("vencimento") or "", r.get("bloco") or "")


def _posicoes(pos, snaps, cfg):
    if not snaps:
        return []
    atual = [r for r in pos if r["data_snapshot"] == snaps[-1]]
    palavras = [_ascii(p) for p in cfg["flag_words"]]
    saida = []
    for r in atual:
        valor, custo = num(r["valor_brl"]), _custo(r)
        item = {"ativo": r["ativo"], "ticker": r.get("ticker", ""), "bloco": r["bloco"],
                "classe": r["classe"], "tipo": tipo_produto(r),
                "quantidade": opt(r.get("quantidade")), "preco_medio": opt(r.get("preco_medio")),
                "preco_mercado": opt(r.get("preco_mercado")), "valor": valor,
                "indexador": r.get("indexador", ""), "vencimento": r.get("vencimento", ""),
                "isento": (r.get("isento_ir") or "").lower() == "sim",
                "fonte": r.get("fonte", ""), "obs": r.get("obs", ""),
                "alerta": any(p in _ascii(r.get("obs")) for p in palavras),
                "custo": custo, "resultado": None, "resultado_pct": None, "metodo": None,
                "desde": None}
        if custo is not None:
            item.update(resultado=valor - custo, metodo="custo",
                        resultado_pct=(valor / custo - 1) if custo else None)
        elif r.get("vencimento"):
            # Titulo com vencimento e uma aplicacao unica: a variacao entre snapshots e rendimento.
            chave = _chave_titulo(r)
            n_hoje = sum(1 for x in atual if _chave_titulo(x) == chave)
            for s in snaps:
                antigos = [x for x in pos if x["data_snapshot"] == s and _chave_titulo(x) == chave]
                if antigos:
                    if len(antigos) == n_hoje == 1 and s != snaps[-1]:
                        v0 = num(antigos[0]["valor_brl"])
                        item.update(resultado=valor - v0, metodo="observado", desde=s,
                                    resultado_pct=(valor / v0 - 1) if v0 else None)
                    break
        saida.append(item)
    return saida


def _data_br(iso):
    iso = str(iso or "")
    return f"{iso[8:10]}/{iso[5:7]}/{iso[0:4]}" if len(iso) >= 10 and iso[4] == "-" else iso


def _custo_da_posicao(pos, ticker, data_venda, qtd):
    """Preco medio que posicoes.csv registra para o papel, no snapshot mais recente ate a data da
    venda em que ele aparece com quantidade (>= a vendida) e preco medio. So entra quando
    transacoes.csv nao tem a compra. Devolve (data do snapshot, preco medio) ou None."""
    achado = None
    for r in pos:
        if (r.get("ticker") or "").strip() != ticker or r.get("data_snapshot", "") > data_venda:
            continue
        q, pm = opt(r.get("quantidade")), opt(r.get("preco_medio"))
        if q is None or pm is None or q + 1e-9 < qtd:
            continue
        if achado is None or r["data_snapshot"] >= achado[0]:
            achado = (r["data_snapshot"], pm)
    return achado


def _realizado(trans, pos):
    """Lucro das vendas. Custo: 1) custo medio das compras de transacoes.csv, na ordem das
    datas; 2) na falta delas, o preco medio registrado em posicoes.csv. Sem nenhum dos dois, a
    venda fica em sem_custo e nao entra no total."""
    carteira, itens, sem_custo, ir = {}, [], [], 0.0
    for t in sorted(trans, key=lambda x: x.get("data", "")):
        ir += num(t.get("ir_brl"))
        tk, tipo = (t.get("ticker") or "").strip(), (t.get("tipo") or "").lower()
        q, v = opt(t.get("quantidade")), num(t.get("valor_brl"))
        if not tk or not q:
            continue
        c = carteira.setdefault(tk, {"q": 0.0, "custo": 0.0})
        if tipo == "compra":
            c["q"] += q
            c["custo"] += v
        elif tipo == "venda":
            if c["q"] + 1e-9 >= q:
                medio = c["custo"] / c["q"]
                itens.append({"data": t["data"], "ticker": tk, "quantidade": q, "venda": v,
                              "custo": medio * q, "resultado": v - medio * q, "base": "compras"})
                c["q"] -= q
                c["custo"] -= medio * q
                continue
            ref = _custo_da_posicao(pos, tk, t["data"], q)
            if ref:
                itens.append({"data": t["data"], "ticker": tk, "quantidade": q, "venda": v,
                              "custo": ref[1] * q, "resultado": v - ref[1] * q, "base": "posicao",
                              "pm": ref[1], "base_data": ref[0]})
            else:
                sem_custo.append({"data": t["data"], "ativo": t.get("ativo") or tk, "venda": v})
    return {"itens": itens, "sem_custo": sem_custo, "ir_pago": ir,
            "total": sum(i["resultado"] for i in itens)}


def _alocacao(posicoes, alvos_rows, b, para_reserva, cfg, hoje):
    validos = [a for a in alvos_rows if a.get("vigencia_inicio", "") <= hoje.isoformat()] or alvos_rows
    versao, vigencia, alvos = None, None, {}
    if validos:
        # ordenacao estavel: entre versoes com a mesma data, vale a que foi gravada por ultimo
        ultimo = sorted(validos, key=lambda a: a.get("vigencia_inicio", ""))[-1]
        versao, vigencia = ultimo["versao_politica"], ultimo["vigencia_inicio"]
        for a in validos:
            if a["versao_politica"] == versao:
                alvos[a["classe"]] = a
    classes = list(alvos)
    for p in posicoes:
        if p["bloco"] in cfg["allocation_blocks"] and p["classe"] not in classes:
            classes.append(p["classe"])
    if cfg["cash_class"] in classes:
        classes.remove(cfg["cash_class"])
        classes.append(cfg["cash_class"])
    base_ordem = b["base"] - para_reserva
    linhas = []
    for c in classes:
        v = sum(p["valor"] for p in posicoes
                if p["classe"] == c and p["bloco"] in cfg["allocation_blocks"])
        a = alvos.get(c)
        alvo = num(a["alvo"]) if a else (0.0 if alvos else None)
        mi = num(a["banda_min"], alvo) if a else alvo
        ma = num(a["banda_max"], alvo) if a else alvo
        if v == 0 and not alvo and not ma:
            continue
        pct = v / b["base"] if b["base"] else 0.0
        situacao = None
        if alvo is not None and c != cfg["cash_class"]:
            situacao = "abaixo" if pct < mi - 1e-12 else ("acima" if pct > ma + 1e-12 else "ok")
        linhas.append({"classe": c, "valor": v, "pct": pct, "alvo": alvo, "min": mi, "max": ma,
                       "situacao": situacao,
                       "falta": (alvo * base_ordem - v) if alvo is not None else None,
                       "instrumento": a.get("instrumento", "") if a else ""})
    return {"versao": versao, "vigencia": vigencia, "linhas": linhas, "base_ordem": base_ordem,
            "soma_pct": sum(l["pct"] for l in linhas),
            "soma_alvo": sum(l["alvo"] or 0 for l in linhas)}


def _gastos(despesas, cfg):
    meses = {}
    for l in despesas:
        tipo, v = l.get("tipo", ""), num(l.get("valor_brl"))
        m = meses.setdefault(l.get("mes", ""), {"renda": 0.0, "outras_entradas": 0.0, "fixo": 0.0,
                                                "variavel": 0.0, "passiva": 0.0, "cats": {},
                                                "itens": []})
        m["itens"].append({"data": l.get("data", ""), "descricao": l.get("descricao", ""),
                           "categoria": l.get("categoria", ""), "tipo": tipo, "valor": v,
                           "obs": l.get("obs", "")})
        if tipo == "Entrada":
            if l.get("categoria") in cfg["income_categories"]:
                m["renda"] += v
            else:
                m["outras_entradas"] += v
            if l.get("categoria") in cfg["passive_income_categories"]:
                m["passiva"] += v
        else:
            m["fixo" if tipo == "Fixo" else "variavel"] += v
            m["cats"][l.get("categoria", "")] = m["cats"].get(l.get("categoria", ""), 0.0) + v
    saida = []
    for mes in sorted(k for k in meses if k):
        m = meses[mes]
        gastos = m["fixo"] + m["variavel"]
        saida.append({"mes": mes, "renda": m["renda"], "outras_entradas": m["outras_entradas"],
                      "fixo": m["fixo"], "variavel": m["variavel"], "gastos": gastos,
                      "sobra": m["renda"] - gastos, "passiva": m["passiva"],
                      "taxa": (m["renda"] - gastos) / m["renda"] if m["renda"] else None,
                      "cats": sorted(m["cats"].items(), key=lambda x: -x[1]),
                      "itens": sorted(m["itens"], key=lambda x: x["data"])})
    return saida


def _aportes(aportes):
    meses = {}
    for a in aportes:
        m = meses.setdefault(a.get("mes", ""), {"executado": 0.0, "planos": []})
        if a.get("status") == "executado":
            m["executado"] += num(a.get("valor_brl"))
        elif a.get("status") == "planejado":
            m["planos"].append(a)
    hist, ordem = [], None
    for mes in sorted(k for k in meses if k):
        m = meses[mes]
        # Um mes pode ter varios planos: vale o lote da ultima fonte registrada.
        lote = [p for p in m["planos"] if p.get("fonte") == m["planos"][-1].get("fonte")] if m["planos"] else []
        planejado = sum(num(p.get("valor_brl")) for p in lote)
        hist.append({"mes": mes, "executado": m["executado"], "planejado": planejado})
        if planejado > 0:
            ordem = {"mes": mes, "fonte": lote[0].get("fonte", ""), "total": planejado,
                     "itens": [{"classe": p.get("classe", ""), "instrumento": p.get("instrumento", ""),
                                "valor": num(p.get("valor_brl"))}
                               for p in lote if num(p.get("valor_brl")) > 0]}
    return hist, ordem


def _ultimos(indicadores, cfg):
    ult = {}
    for i in indicadores:
        k = i.get("indicador", "")
        if k and i.get("data_ref", "") >= ult.get(k, {}).get("data_ref", ""):
            ult[k] = i
    return [{"indicador": k, "valor": opt(ult[k].get("valor")), "unidade": ult[k].get("unidade", ""),
             "data": ult[k].get("data_ref", ""), "fonte": ult[k].get("fonte", "")}
            for k in cfg["benchmarks"] if k in ult]


def _gasto_medio(gastos, hoje):
    """Media de gastos dos ultimos 3 meses ja fechados (o mes em andamento fica de fora)."""
    fechados = [g for g in gastos if g["mes"] < hoje.isoformat()[:7] and g["gastos"] > 0][-3:]
    if not fechados:
        return None, 0
    return sum(g["gastos"] for g in fechados) / len(fechados), len(fechados)


def _plural(n, um, varios):
    return f"{n} {um if n == 1 else varios}"


# ---------------------------------------------------------------- agenda
# Ordem dos grupos dentro de um dia. A tela usa a mesma chave para cor, icone e filtro.
GRUPOS_AGENDA = ("recebimento", "gasto", "investimento", "compromisso")
# tipo da operacao: (singular, plural, preposicao, sentido do dinheiro na conta)
_OPERACOES = {"compra": ("Compra", "compras", "de", "saida"),
              "venda": ("Venda", "vendas", "de", "entrada"),
              "aplicacao": ("Aplicação", "aplicações", "em", "saida"),
              "resgate": ("Resgate", "resgates", "de", "entrada")}
# "evento" das datas importantes, escrito sem acento no arquivo, vira rotulo legivel
_ROTULOS_EVENTO = {"acao": "ação", "revisao": "revisão", "conferencia": "conferência",
                   "liquidacao": "liquidação", "vencimento": "vencimento", "pagamento": "pagamento",
                   "recebimento": "recebimento", "lembrete": "lembrete"}


def _dia(v):
    """Data ISO valida (AAAA-MM-DD) ou None. Linha sem data valida fica fora da agenda."""
    try:
        return date.fromisoformat(str(v or "").strip()[:10])
    except ValueError:
        return None


def _aberto(v):
    """Data importante em aberto. Situacao vazia conta como aberta; maiuscula nao muda nada."""
    return (v.get("status") or "").strip().lower() in ("", "aberto")


def _texto(v, limite=None):
    """Texto numa linha so. Traco sozinho conta como vazio. Com limite, corta com reticencias."""
    s = " ".join(str(v or "").split())
    if not s.strip("-\u2013\u2014 "):
        return ""
    return s if not limite or len(s) <= limite else s[:limite - 1].rstrip() + "\u2026"


def agenda(tables, hoje, rotulos=None):
    """Eventos de dinheiro por dia: gastos e entradas, compras e vendas, datas importantes.

    Cada evento: data, grupo, titulo, detalhe, valor (ou None), status (feito, previsto,
    atrasado), origem (nome amigavel da tabela), sentido (entrada, saida ou None), rotulo, n.
    Despesa e operacao com data futura contam como previstas. Data importante em aberto: prevista
    de hoje em diante, atrasada antes de hoje; com outro status, feita."""
    rot, h = rotulos or {}, hoje.isoformat()
    eventos = []

    def add(dia, grupo, titulo, detalhe, valor, status, origem, sentido=None, rotulo="", n=1):
        eventos.append({"data": dia, "grupo": grupo, "titulo": titulo, "detalhe": detalhe,
                        "valor": valor, "status": status, "origem": rot.get(origem, origem),
                        "sentido": sentido, "rotulo": rotulo, "n": n})

    for l in tables.get("despesas", []):
        d = _dia(l.get("data"))
        if not d:
            continue
        entrada = l.get("tipo") == "Entrada"
        add(d.isoformat(), "recebimento" if entrada else "gasto",
            _texto(l.get("descricao")) or _texto(l.get("categoria")) or ("Entrada" if entrada else "Gasto"),
            _texto(l.get("categoria"), 80), opt(l.get("valor_brl")),
            "previsto" if d > hoje else "feito", "despesas", "entrada" if entrada else "saida")

    # Operacoes iguais (mesmo dia, tipo e investimento) viram uma linha so, com o valor somado.
    juntas = {}
    for t in tables.get("transacoes", []):
        d = _dia(t.get("data"))
        if not d:
            continue
        tipo_txt = _texto(t.get("tipo"))
        ativo = _texto(t.get("ativo")) or _texto(t.get("ticker"))
        g = juntas.setdefault((d, _ascii(tipo_txt).lower(), ativo),
                              {"n": 0, "valor": None, "classe": "", "tipo": tipo_txt})
        g["n"] += 1
        v = opt(t.get("valor_brl"))
        if v is not None:
            g["valor"] = (g["valor"] or 0.0) + v
        g["classe"] = g["classe"] or _texto(t.get("classe"), 60)
    for (d, tipo, ativo), g in juntas.items():
        um, varios, prep, sentido = _OPERACOES.get(
            tipo, (g["tipo"][:1].upper() + g["tipo"][1:] or "Operação", g["tipo"] or "operações", "de", None))
        nome = um if g["n"] == 1 else f"{g['n']} {varios}"
        add(d.isoformat(), "investimento", f"{nome} {prep} {ativo}" if ativo else nome, g["classe"],
            g["valor"], "previsto" if d > hoje else "feito", "transacoes", sentido, n=g["n"])

    for v in tables.get("vencimentos", []):
        d = _dia(v.get("data"))
        if not d:
            continue
        aberto = _aberto(v)
        evento = _texto(v.get("evento"), 40)
        chave = _ascii(evento).strip().lower()
        rotulo = _ROTULOS_EVENTO.get(chave, evento)
        valor = opt(v.get("valor_aprox_brl"))
        add(d.isoformat(), "compromisso",
            _texto(v.get("ativo"), 120) or (rotulo[:1].upper() + rotulo[1:]) or "Data importante",
            _texto(v.get("acao"), 160), valor if valor else None,
            ("previsto" if d >= hoje else "atrasado") if aberto else "feito", "vencimentos",
            "saida" if chave == "pagamento" else "entrada" if chave == "recebimento" else None, rotulo)

    ordem = {g: i for i, g in enumerate(GRUPOS_AGENDA)}
    eventos.sort(key=lambda e: (e["data"], ordem[e["grupo"]], e["titulo"].lower()))

    def vazio():
        return {"entrou": 0.0, "saiu": 0.0, "investido": 0.0, "resgatado": 0.0, "a_receber": 0.0,
                "a_pagar": 0.0, "valor_aberto": 0.0, "previstos": 0, "atrasados": 0, "n": 0}

    dias, meses, fim = {}, {}, (hoje + timedelta(days=30)).isoformat()
    janela = {"a_receber": 0.0, "a_pagar": 0.0, "n": 0}
    for e in eventos:
        v = e["valor"] or 0.0
        for t in (dias.setdefault(e["data"], vazio()), meses.setdefault(e["data"][:7], vazio())):
            t["n"] += 1
            if e["status"] == "feito":
                if e["grupo"] == "recebimento":
                    t["entrou"] += v
                elif e["grupo"] == "gasto":
                    t["saiu"] += v
                elif e["grupo"] == "investimento" and e["sentido"]:   # tipo desconhecido fica fora da soma
                    t["investido" if e["sentido"] == "saida" else "resgatado"] += v
                continue
            t["previstos" if e["status"] == "previsto" else "atrasados"] += 1
            t["valor_aberto"] += v
            if e["sentido"] == "entrada":
                t["a_receber"] += v
            elif e["sentido"] == "saida":
                t["a_pagar"] += v
        if e["status"] == "previsto" and h <= e["data"] <= fim:
            janela["n"] += 1
            if e["sentido"] == "entrada":
                janela["a_receber"] += v
            elif e["sentido"] == "saida":
                janela["a_pagar"] += v
    # arredonda so no fim, depois de todas as somas
    for t in [*dias.values(), *meses.values(), janela]:
        for k, x in t.items():
            if isinstance(x, float):
                t[k] = round(x, 2)
    for e in eventos:
        if e["valor"] is not None:
            e["valor"] = round(e["valor"], 2)
    return {"hoje": h, "amanha": (hoje + timedelta(days=1)).isoformat(), "eventos": eventos,
            "dias": dias, "meses": meses, "proximos_30": janela,
            "atrasados": sum(1 for e in eventos if e["status"] == "atrasado")}


def build(tables, params, cfg, hoje=None, rotulos=None):
    hoje = hoje or date.today()
    pos = [r for r in tables["posicoes"] if r.get("data_snapshot")]
    snaps = sorted({r["data_snapshot"] for r in pos})
    # pendencias: o que falta para o painel ficar completo, em linguagem simples e com a acao
    # que resolve (a tela transforma "acao" em botao).
    pend = []

    posicoes = _posicoes(pos, snaps, cfg)
    b = _blocos([r for r in pos if r["data_snapshot"] == snaps[-1]] if snaps else [], cfg)

    meta_reserva, origem_reserva = _param(params, "META", "RESERVA")
    aporte_mensal, origem_aporte = _param(params, "APORTE", "MENSAL")
    para_reserva = min(b["caixa"], max(0.0, meta_reserva - b["reserva"])) if meta_reserva else 0.0

    # Resultado por tipo de produto
    por_tipo = {}
    for p in posicoes:
        t = por_tipo.setdefault(p["tipo"], {"tipo": p["tipo"], "valor": 0.0, "custo": 0.0,
                                            "sobre_custo": 0.0, "observado": 0.0, "n": 0,
                                            "n_custo": 0, "n_observado": 0, "n_sem_dado": 0})
        t["valor"] += p["valor"]
        t["n"] += 1
        if p["metodo"] == "custo":
            t["sobre_custo"] += p["resultado"]
            t["custo"] += p["custo"]
            t["n_custo"] += 1
        elif p["metodo"] == "observado":
            t["observado"] += p["resultado"]
            t["n_observado"] += 1
        else:
            t["n_sem_dado"] += 1
    por_tipo = sorted(por_tipo.values(), key=lambda t: -t["valor"])
    sem_resultado = [p["ativo"] for p in posicoes
                     if p["metodo"] is None and p["tipo"] != "Conta" and p["valor"]]
    desde = sorted({p["desde"] for p in posicoes if p["desde"]})
    alertas = sum(1 for p in posicoes if p["alerta"])

    realizado = _realizado(tables["transacoes"], pos)

    evolucao = []
    for s in snaps:
        rows = [r for r in pos if r["data_snapshot"] == s]
        e = _blocos(rows, cfg)
        e["data"] = s
        e["sobre_custo"] = sum(num(r["valor_brl"]) - _custo(r) for r in rows if _custo(r) is not None)
        evolucao.append(e)

    gastos = _gastos(tables["despesas"], cfg)
    gasto_medio, n_media = _gasto_medio(gastos, hoje)
    hist_aportes, ordem = _aportes(tables["aportes"])
    alocacao = _alocacao(posicoes, tables["alvos"], b, para_reserva, cfg, hoje)

    if posicoes:
        if meta_reserva is None:
            pend.append({"texto": "Defina a meta da sua reserva de emergência para acompanhar o "
                                  "quanto falta.", "acao": "metas", "botao": "Definir metas"})
        if not alocacao["versao"]:
            pend.append({"texto": "Defina como quer dividir seus investimentos para comparar a "
                                  "carteira com a meta.", "acao": "metas", "botao": "Definir metas"})
        if sem_resultado:
            pend.append({"texto": "Sem o valor investido, o painel não calcula o lucro de: "
                                  + "; ".join(sem_resultado) + ".",
                         "acao": "atualizar", "botao": "Informar valores"})
        if alertas:
            pend.append({"texto": _plural(alertas, "investimento está", "investimentos estão")
                                  + " com valor estimado. Atualize com o extrato mais recente.",
                         "acao": "atualizar", "botao": "Atualizar valores"})
    if realizado["sem_custo"]:
        pend.append({"texto": "Falta registrar a compra para calcular o lucro da venda de "
                              + "; ".join(f"{x['ativo']} em {_data_br(x['data'])}"
                                          for x in realizado["sem_custo"]) + ".",
                     "acao": "transacoes", "botao": "Registrar compra"})

    eventos = sorted((v for v in tables["vencimentos"]
                      if v.get("data", "") >= hoje.isoformat() and _aberto(v)), key=lambda v: v["data"])
    eventos = [{"data": v["data"], "evento": v.get("evento", ""), "ativo": v.get("ativo", ""),
                "valor": opt(v.get("valor_aprox_brl")), "acao": v.get("acao", "")} for v in eventos]
    escada = sorted(({"data": p["vencimento"], "ativo": p["ativo"], "tipo": p["tipo"],
                      "valor": p["valor"], "indexador": p["indexador"]}
                     for p in posicoes if p["vencimento"]), key=lambda x: x["data"])

    ult12 = gastos[-12:]
    return {
        # vazio: pasta nova, sem nada. A tela mostra os primeiros passos.
        "vazio": not any(tables[n] for n in tables),
        "tem": {"posicoes": bool(posicoes), "gastos": bool(gastos), "metas": bool(alocacao["versao"])},
        "snapshot": snaps[-1] if snaps else None, "hoje": hoje.isoformat(),
        "blocos": b,
        "posicoes": posicoes,
        "alertas_posicao": alertas,
        "resultado": {
            "sobre_custo": sum(p["resultado"] for p in posicoes if p["metodo"] == "custo"),
            "custo_total": sum(p["custo"] for p in posicoes if p["metodo"] == "custo"),
            "observado": sum(p["resultado"] for p in posicoes if p["metodo"] == "observado"),
            "observado_desde": desde[0] if desde else None,
            "n_sem_custo": len(sem_resultado),
            "por_tipo": por_tipo, "realizado": realizado,
        },
        "alocacao": alocacao,
        "reserva": {"atual": b["reserva"], "meta": meta_reserva, "para_reserva": para_reserva,
                    "origem": origem_reserva, "gasto_medio": gasto_medio, "n_meses_media": n_media,
                    "meses": b["reserva"] / gasto_medio if gasto_medio else None},
        "aporte_mensal": aporte_mensal, "aporte_origem": origem_aporte,
        "evolucao": evolucao,
        "gastos": gastos,
        "passiva": {"meses": [{"mes": g["mes"], "valor": g["passiva"]} for g in gastos],
                    "total_12m": sum(g["passiva"] for g in ult12), "n_meses": len(ult12)},
        "aportes": hist_aportes, "ordem": ordem,
        "eventos": eventos, "escada": escada,
        "agenda": agenda(tables, hoje, rotulos),
        "indicadores": _ultimos(tables["indicadores"], cfg),
        "parametros": params,
        "pendencias": pend,
        "config": _cfg_publico(cfg),
    }


def _cfg_publico(cfg):
    return {"append_only": bool(cfg.get("append_only")), "simulator": cfg.get("simulator"),
            "disclaimer": cfg.get("disclaimer"), "allocation_blocks": cfg["allocation_blocks"],
            "cash_class": cfg["cash_class"], "reserve_block": cfg["reserve_block"],
            "income_categories": cfg["income_categories"]}
