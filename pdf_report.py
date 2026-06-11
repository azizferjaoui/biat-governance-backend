"""
pdf_report.py — Rapport PDF professionnel BIAT Governance
"""
import json, io
from datetime import datetime
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.enums import TA_LEFT, TA_CENTER, TA_RIGHT
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
    HRFlowable, KeepTogether, PageBreak
)

C_DARK    = colors.HexColor('#0D1117')
C_DARK2   = colors.HexColor('#161B22')
C_DARK3   = colors.HexColor('#1C2128')
C_PURPLE  = colors.HexColor('#C042FF')
C_GREEN   = colors.HexColor('#22C55E')
C_RED     = colors.HexColor('#F43F5E')
C_ORANGE  = colors.HexColor('#F59E0B')
C_BLUE    = colors.HexColor('#3B82F6')
C_GREY    = colors.HexColor('#8B949E')
C_GREY2   = colors.HexColor('#6E7681')
C_LINE    = colors.HexColor('#E2E8F0')
C_LINE2   = colors.HexColor('#CBD5E1')
C_BG      = colors.HexColor('#F8FAFC')
C_BG2     = colors.HexColor('#F1F5F9')
C_WHITE   = colors.white
C_YAML_BG = colors.HexColor('#0D1117')
C_YAML_FG = colors.HexColor('#E6EDF3')
C_YAML_KEY= colors.HexColor('#79C0FF')
C_YAML_VAL= colors.HexColor('#A5D6FF')
C_TEAL    = colors.HexColor('#02C39A')

def _sc(score):
    if score is None: return C_GREY
    if score >= 80: return C_GREEN
    if score >= 60: return C_ORANGE
    return C_RED

def _stc(status):
    return {
        'PASSED':C_GREEN,'PUBLISHED':C_TEAL,'HUMAN_APPROVED':C_BLUE,
        'FAILED':C_RED,'PENDING':C_ORANGE,'HUMAN_REJECTED':C_GREY,
    }.get(status, C_GREY)

def P(text, **kw):
    kw.setdefault('wordWrap','CJK')
    return Paragraph(str(text), ParagraphStyle('_',**kw))

def safe(text, maxlen=None):
    t = str(text or '—').strip()
    if maxlen and len(t) > maxlen:
        t = t[:maxlen-1] + '…'
    return t

def generate_audit_pdf(audit_data: dict) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4,
        leftMargin=15*mm, rightMargin=15*mm,
        topMargin=12*mm, bottomMargin=14*mm,
        title=f"Rapport Gouvernance BIAT — {audit_data.get('spec_id','?')}",
        author="BIAT AI Governance Platform"
    )
    story = []

    spec_id   = audit_data.get('spec_id','Inconnu')
    audit_id  = audit_data.get('id','?')
    status    = audit_data.get('status','?')
    score     = audit_data.get('score')
    timestamp = audit_data.get('timestamp','')
    source    = audit_data.get('source','API-Pipeline')

    ai = audit_data.get('ai_analysis') or {}
    if isinstance(ai, str):
        try: ai = json.loads(ai)
        except: ai = {}

    ia_eval        = ai.get('ia_eval') or {}
    qdrant         = ai.get('qdrant') or {}
    testing        = ai.get('testing_pipeline') or {}
    corrected_yaml = ai.get('corrected_yaml','')
    rl_score       = ai.get('rl_final_score') or ai.get('rl_score')
    model          = ai.get('model','openai/gpt-oss-120b')
    recorrect      = ai.get('recorrect_cycles',0)

    try: ts = datetime.fromisoformat(timestamp).strftime('%d/%m/%Y  %H:%M')
    except: ts = str(timestamp)[:16]

    W = 177*mm

    BASE_TABLE = [
        ('ROWBACKGROUNDS',(0,1),(-1,-1),[C_WHITE,C_BG]),
        ('GRID',(0,0),(-1,-1),0.25,C_LINE),
        ('LINEBELOW',(0,0),(-1,0),0.5,C_LINE2),
        ('LEFTPADDING',(0,0),(-1,-1),9),
        ('RIGHTPADDING',(0,0),(-1,-1),9),
        ('TOPPADDING',(0,0),(-1,-1),7),
        ('BOTTOMPADDING',(0,0),(-1,-1),7),
        ('VALIGN',(0,0),(-1,-1),'MIDDLE'),
    ]
    HEADER_ROW = [
        ('BACKGROUND',(0,0),(-1,0),C_DARK),
        ('TOPPADDING',(0,0),(-1,0),8),
        ('BOTTOMPADDING',(0,0),(-1,0),8),
    ]

    def TH(text, align=TA_LEFT):
        return P(f'<b>{text}</b>', fontSize=7.5, fontName='Helvetica-Bold',
                 textColor=C_WHITE, alignment=align)

    def TD(text, fc=C_DARK, fs=8, bold=False, align=TA_LEFT, mono=False):
        fn = 'Courier' if mono else ('Helvetica-Bold' if bold else 'Helvetica')
        return P(str(text), fontSize=fs, fontName=fn, textColor=fc, alignment=align)

    def section_title(num, title, color=C_PURPLE):
        story.append(KeepTogether([
            Spacer(1,2*mm),
            Table([[
                P(str(num), fontSize=8.5, textColor=C_WHITE,
                  fontName='Helvetica-Bold', alignment=TA_CENTER),
                P(f'<b>{title}</b>', fontSize=10.5,
                  textColor=colors.HexColor('#1E293B'), fontName='Helvetica-Bold')
            ]], colWidths=[7*mm,W-7*mm],
            style=[
                ('BACKGROUND',(0,0),(0,-1),color),
                ('BACKGROUND',(1,0),(1,-1),C_BG2),
                ('LEFTPADDING',(0,0),(0,-1),0),
                ('RIGHTPADDING',(0,0),(0,-1),0),
                ('TOPPADDING',(0,0),(-1,-1),7),
                ('BOTTOMPADDING',(0,0),(-1,-1),7),
                ('LEFTPADDING',(1,0),(1,-1),11),
                ('VALIGN',(0,0),(-1,-1),'MIDDLE'),
            ]),
            Spacer(1,3*mm),
        ]))

    # ── HEADER ──
    story.append(Table([['']], colWidths=[W],
        style=[('BACKGROUND',(0,0),(-1,-1),C_PURPLE),
               ('ROWHEIGHTS',(0,0),(-1,-1),3)]))
    story.append(Spacer(1,2*mm))

    story.append(Table(
        [[P('<b>BIAT</b>', fontSize=11, textColor=C_PURPLE, fontName='Helvetica-Bold'),
          P('AI&nbsp;GOVERNANCE&nbsp;PLATFORM', fontSize=7, textColor=C_GREY2,
            fontName='Helvetica', alignment=TA_RIGHT)]],
        colWidths=[W*0.5,W*0.5],
        style=[('TOPPADDING',(0,0),(-1,-1),0),('BOTTOMPADDING',(0,0),(-1,-1),0),
               ('LEFTPADDING',(0,0),(-1,-1),1),('RIGHTPADDING',(0,0),(-1,-1),1),
               ('VALIGN',(0,0),(-1,-1),'MIDDLE')]
    ))
    story.append(Spacer(1,3*mm))

    story.append(Table([
        [P(f'<b>{safe(spec_id)}</b>', fontSize=15, textColor=C_WHITE,
           fontName='Helvetica-Bold'),
         P(f'Audit&nbsp;<b>#{audit_id}</b>', fontSize=10, textColor=C_TEAL,
           fontName='Helvetica-Bold', alignment=TA_RIGHT)],
        [P('Rapport de gouvernance OpenAPI', fontSize=8, textColor=C_GREY,
           fontName='Helvetica'),
         P(ts, fontSize=8, textColor=C_GREY, fontName='Helvetica', alignment=TA_RIGHT)],
    ], colWidths=[W*0.65,W*0.35],
    style=[
        ('BACKGROUND',(0,0),(-1,-1),C_DARK),
        ('LEFTPADDING',(0,0),(-1,-1),14),
        ('RIGHTPADDING',(0,0),(-1,-1),14),
        ('TOPPADDING',(0,0),(-1,0),14),
        ('BOTTOMPADDING',(0,0),(-1,0),5),
        ('TOPPADDING',(0,1),(-1,1),3),
        ('BOTTOMPADDING',(0,1),(-1,-1),14),
        ('VALIGN',(0,0),(-1,-1),'MIDDLE'),
    ]))
    story.append(Spacer(1,1*mm))

    sc = _stc(status)
    gen_date = datetime.now().strftime('%d/%m/%Y  %H:%M')
    story.append(Table(
        [[P(f'Statut&nbsp;:&nbsp;<b>{status}</b>&nbsp;&nbsp;|&nbsp;&nbsp;'
            f'Source&nbsp;:&nbsp;{source}&nbsp;&nbsp;|&nbsp;&nbsp;'
            f'Généré&nbsp;le&nbsp;{gen_date}',
            fontSize=7.5, textColor=C_WHITE, fontName='Helvetica')]],
        colWidths=[W],
        style=[
            ('BACKGROUND',(0,0),(-1,-1),sc),
            ('LEFTPADDING',(0,0),(-1,-1),14),
            ('RIGHTPADDING',(0,0),(-1,-1),14),
            ('TOPPADDING',(0,0),(-1,-1),7),
            ('BOTTOMPADDING',(0,0),(-1,-1),7),
        ]
    ))
    story.append(Spacer(1,7*mm))

    # ── KPI CARDS ──
    kw = W/4 - 1*mm

    def kpi_card(label, value, vc=C_WHITE, bg=C_DARK2):
        val_str = safe(value, maxlen=12)
        return Table(
            [[P(label, fontSize=6.5, textColor=C_GREY, fontName='Helvetica',
                alignment=TA_CENTER)],
             [P(f'<b>{val_str}</b>', fontSize=16, textColor=vc,
                fontName='Helvetica-Bold', alignment=TA_CENTER)]],
            colWidths=[kw],
            style=[
                ('BACKGROUND',(0,0),(-1,-1),bg),
                ('LEFTPADDING',(0,0),(-1,-1),4),
                ('RIGHTPADDING',(0,0),(-1,-1),4),
                ('TOPPADDING',(0,0),(-1,0),9),
                ('BOTTOMPADDING',(0,0),(-1,0),3),
                ('TOPPADDING',(0,1),(-1,-1),3),
                ('BOTTOMPADDING',(0,1),(-1,-1),11),
                ('VALIGN',(0,0),(-1,-1),'MIDDLE'),
            ]
        )

    t_status      = (testing or {}).get('status','—') or '—'
    t_status_safe = safe(t_status, maxlen=11)
    model_safe    = safe((model or '').split('/')[-1], maxlen=13)
    score_safe    = f"{score}/100" if score is not None else '—'
    rl_safe       = f"{rl_score}/100" if rl_score else '—'

    story.append(Table(
        [[kpi_card('Score Spectral', score_safe, _sc(score)),
          kpi_card('Score RL', rl_safe, _sc(rl_score) if rl_score else C_GREY),
          kpi_card('Tests', t_status_safe,
                   C_GREEN if t_status=='TESTS_PASSED' else (C_RED if testing else C_GREY)),
          kpi_card('Modèle IA', model_safe, C_PURPLE)]],
        colWidths=[kw]*4,
        style=[('LEFTPADDING',(0,0),(-1,-1),1),('RIGHTPADDING',(0,0),(-1,-1),1),
               ('TOPPADDING',(0,0),(-1,-1),0),('BOTTOMPADDING',(0,0),(-1,-1),0)]
    ))
    story.append(Spacer(1,8*mm))

    # ── 1. QDRANT ──
    if qdrant:
        section_title('1','Déduplication Qdrant')
        level = qdrant.get('level','NONE')
        lc = {'BLOCKED':C_RED,'WARNING':C_ORANGE,'RAG_ONLY':C_BLUE,'NONE':C_GREEN}.get(level,C_GREY)
        desc_map = {
            'BLOCKED':  'Doublon identique bloqué (similarité ≥ 98%)',
            'WARNING':  'Spec similaire — vérification recommandée (≥ 80%)',
            'RAG_ONLY': 'Contexte RAG injecté dans le prompt LLM (≥ 70%)',
            'NONE':     'Spec unique — aucun doublon détecté dans Qdrant',
        }
        sim_api = safe(qdrant.get('similar_api'), maxlen=28)
        sim_val = f"{qdrant.get('similarity',0)*100:.1f}%" if qdrant.get('similarity') else '—'
        rag_val = f"x{qdrant.get('rag_count',0)}" if qdrant.get('rag_count') else '—'

        rows = [[TH('Niveau'),TH('Description'),TH('API similaire'),
                 TH('Similarité',TA_CENTER),TH('RAG',TA_CENTER)]]
        rows.append([
            TD(level, fc=lc, fs=8.5, bold=True),
            TD(desc_map.get(level,'—'), fc=C_DARK),
            TD(sim_api, fc=C_BLUE, mono=True),
            TD(sim_val, fc=lc, bold=True, align=TA_CENTER),
            TD(rag_val, fc=C_DARK, align=TA_CENTER),
        ])
        t = Table(rows, colWidths=[22*mm,70*mm,42*mm,22*mm,15*mm])
        t.setStyle(TableStyle(HEADER_ROW + BASE_TABLE))
        story.append(t)
        story.append(Spacer(1,6*mm))

    # ── 2. MOE ──
    if ia_eval:
        section_title('2', f'Conseil IA — MoE  ·  {model}')
        lats = ia_eval.get('latency_ms') or {}
        experts = [
            ('Design',      'REST · Nommage · Structure', C_PURPLE,
             ia_eval.get('design_score'),   lats.get('design')),
            ('Security',    'OWASP · Auth · Chiffrement', C_ORANGE,
             ia_eval.get('security_score'), lats.get('security')),
            ('BIAT Policy', 'WSO2 · Standards bancaires', C_TEAL,
             ia_eval.get('chairman_score'), lats.get('biat')),
        ]
        rows = [[TH('Expert'),TH('Domaine'),TH('Score',TA_CENTER),
                 TH('Progression'),TH('Latence',TA_CENTER)]]
        for name, domain, ec, sc_, lat in experts:
            pct    = int(sc_ or 0)
            filled = round(pct/10)
            bar    = '█'*filled + '░'*(10-filled)
            lat_   = f"{lat/1000:.1f}s" if lat else '—'
            rows.append([
                TD(name,   fc=ec,    bold=True, fs=8.5),
                TD(domain, fc=C_DARK),
                TD(f'{sc_}/100' if sc_ is not None else '—',
                   fc=_sc(sc_), bold=True, align=TA_CENTER),
                TD(bar,    fc=ec,    mono=True, fs=8),
                TD(lat_,   fc=C_GREY, align=TA_CENTER),
            ])
        t = Table(rows, colWidths=[28*mm,58*mm,22*mm,46*mm,17*mm])
        t.setStyle(TableStyle(HEADER_ROW + BASE_TABLE + [
            ('ALIGN',(2,0),(2,-1),'CENTER'),
            ('ALIGN',(4,0),(4,-1),'CENTER'),
        ]))
        story.append(t)
        story.append(Spacer(1,3*mm))

        rl_txt  = f'Score RL Final  <b>{rl_score}/100</b>' if rl_score else 'Score RL Final  <b>—</b>'
        rec_txt = f'  |  Cycles recorrection : <b>{recorrect}</b>' if recorrect else ''
        story.append(Table(
            [[TD(f'Modèle : <b>{model}</b>', fc=C_GREY2, fs=8),
              P(rl_txt+rec_txt, fontSize=9.5, fontName='Helvetica-Bold',
                textColor=_sc(rl_score) if rl_score else C_GREY, alignment=TA_RIGHT)]],
            colWidths=[W*0.48, W*0.52],
            style=[
                ('BACKGROUND',(0,0),(-1,-1),C_BG2),
                ('LEFTPADDING',(0,0),(-1,-1),12),
                ('RIGHTPADDING',(0,0),(-1,-1),12),
                ('TOPPADDING',(0,0),(-1,-1),9),
                ('BOTTOMPADDING',(0,0),(-1,-1),9),
                ('VALIGN',(0,0),(-1,-1),'MIDDLE'),
                ('GRID',(0,0),(-1,-1),0.25,C_LINE),
            ]
        ))
        story.append(Spacer(1,6*mm))

    # ── 3. TESTING ──
    if testing:
        section_title('3','Pipeline de Tests — Dredd + Schemathesis')
        summary = testing.get('summary') or {}
        dredd   = testing.get('dredd')        or {}
        schema  = testing.get('schemathesis') or {}
        t_stat  = testing.get('status','NOT_TESTED')
        pr      = summary.get('pass_rate',0)
        bar_c   = C_GREEN if t_stat=='TESTS_PASSED' else C_RED

        story.append(Table(
            [[P(f'<b>{t_stat}</b>', fontSize=9.5, textColor=C_WHITE,
                fontName='Helvetica-Bold'),
              P(f'Pass rate : <b>{pr}%</b>  |  '
                f'Tests : <b>{summary.get("total_passed",0)}/{summary.get("total_tests",0)}</b>',
                fontSize=8.5, textColor=C_WHITE, fontName='Helvetica', alignment=TA_RIGHT)]],
            colWidths=[W*0.38,W*0.62],
            style=[
                ('BACKGROUND',(0,0),(-1,-1),bar_c),
                ('LEFTPADDING',(0,0),(-1,-1),13),
                ('RIGHTPADDING',(0,0),(-1,-1),13),
                ('TOPPADDING',(0,0),(-1,-1),9),
                ('BOTTOMPADDING',(0,0),(-1,-1),9),
                ('VALIGN',(0,0),(-1,-1),'MIDDLE'),
            ]
        ))
        story.append(Spacer(1,3*mm))

        rows = [[TH('Outil'),TH('Résultat',TA_CENTER),
                 TH('Passés',TA_CENTER),TH('Échecs',TA_CENTER),TH('Durée',TA_CENTER)]]
        for tool_name, tool_data in [
            ('Dredd — contract testing', dredd),
            ('Schemathesis — property-based fuzzing', schema)
        ]:
            ok  = tool_data.get('passed')
            rc  = C_GREEN if ok else C_RED
            dur = tool_data.get('duration_ms',0)
            dur_txt = f"{dur/1000:.1f}s" if dur >= 1000 else f"{dur}ms"
            rows.append([
                TD(tool_name, fc=C_DARK),
                P('<b>PASSED</b>' if ok else '<b>FAILED</b>',
                  fontSize=8, fontName='Helvetica-Bold', textColor=rc, alignment=TA_CENTER),
                TD(str(tool_data.get('passed_count',0)), fc=C_GREEN, bold=True, align=TA_CENTER),
                TD(str(tool_data.get('failed_count',0)),
                   fc=C_RED if tool_data.get('failed_count') else C_GREY,
                   bold=bool(tool_data.get('failed_count')), align=TA_CENTER),
                TD(dur_txt, fc=C_GREY, align=TA_CENTER),
            ])
        t = Table(rows, colWidths=[72*mm,28*mm,22*mm,22*mm,27*mm])
        t.setStyle(TableStyle(HEADER_ROW + BASE_TABLE + [('ALIGN',(1,0),(-1,-1),'CENTER')]))
        story.append(t)

        failures = summary.get('all_failures') or []
        if failures:
            story.append(Spacer(1,4*mm))
            story.append(Table(
                [[P('<b>Violations détectées</b>', fontSize=8.5,
                    fontName='Helvetica-Bold', textColor=C_RED)]],
                colWidths=[W],
                style=[
                    ('BACKGROUND',(0,0),(-1,-1),colors.HexColor('#FFF5F5')),
                    ('LEFTPADDING',(0,0),(-1,-1),10),
                    ('TOPPADDING',(0,0),(-1,-1),6),
                    ('BOTTOMPADDING',(0,0),(-1,-1),6),
                ]
            ))
            vrows = [[TH('Endpoint / Schéma'),TH('Message'),TH('Type',TA_CENTER)]]
            for f in failures[:8]:
                vrows.append([
                    TD(safe(f.get('endpoint') or f.get('schema','?'), maxlen=35),
                       fc=C_BLUE, mono=True, fs=7.5),
                    TD(safe(f.get('message',''), maxlen=70), fc=C_DARK, fs=7.5),
                    TD(safe(f.get('type','schema'), maxlen=12), fc=C_GREY, align=TA_CENTER),
                ])
            vt = Table(vrows, colWidths=[58*mm,90*mm,23*mm])
            vt.setStyle(TableStyle([
                ('BACKGROUND',(0,0),(-1,0),colors.HexColor('#7F1D1D')),
                ('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.HexColor('#FFF5F5'),C_WHITE]),
                ('GRID',(0,0),(-1,-1),0.25,colors.HexColor('#FECACA')),
                ('LEFTPADDING',(0,0),(-1,-1),8),('RIGHTPADDING',(0,0),(-1,-1),8),
                ('TOPPADDING',(0,0),(-1,-1),6),('BOTTOMPADDING',(0,0),(-1,-1),6),
                ('VALIGN',(0,0),(-1,-1),'MIDDLE'),
                ('ALIGN',(2,0),(2,-1),'CENTER'),
            ]))
            story.append(vt)
        story.append(Spacer(1,6*mm))

    # ── 4. YAML ──
    if corrected_yaml:
        story.append(PageBreak())
        section_title('4', f"YAML Corrigé par l'IA  ·  {model}", color=C_TEAL)

        tags = ['Prêt WSO2']
        if recorrect: tags.append(f'Recorrection x{recorrect}')
        if (testing or {}).get('status')=='TESTS_PASSED': tags.append('TESTS_PASSED')
        tags_str = '   |   '.join(tags)

        story.append(Table(
            [[P(tags_str, fontSize=7.5, textColor=colors.HexColor('#A5D6FF'),
                fontName='Helvetica'),
              P(safe(model, maxlen=30), fontSize=7.5, textColor=C_TEAL,
                fontName='Courier', alignment=TA_RIGHT)]],
            colWidths=[W*0.6,W*0.4],
            style=[
                ('BACKGROUND',(0,0),(-1,-1),C_DARK2),
                ('LEFTPADDING',(0,0),(-1,-1),12),('RIGHTPADDING',(0,0),(-1,-1),12),
                ('TOPPADDING',(0,0),(-1,-1),6),('BOTTOMPADDING',(0,0),(-1,-1),6),
                ('VALIGN',(0,0),(-1,-1),'MIDDLE'),
            ]
        ))
        story.append(Spacer(1,0.5*mm))

        lines = corrected_yaml.split('\n')
        yaml_rows = []
        for i, line in enumerate(lines[:80], start=1):
            stripped = line.strip()
            if stripped.startswith('#'):
                fc = C_GREY
            elif stripped in ('openapi:','info:','paths:','components:',
                               'security:','tags:','servers:'):
                fc = colors.HexColor('#FF7B72')
            elif stripped.endswith(':') and not stripped.startswith('-'):
                fc = C_YAML_KEY
            elif ': ' in line:
                fc = C_YAML_KEY
            elif stripped.startswith('- ') or stripped == '-':
                fc = C_YAML_VAL
            else:
                fc = C_YAML_FG

            display = line.replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')
            yaml_rows.append([
                P(str(i), fontSize=6, fontName='Courier',
                  textColor=colors.HexColor('#484F58'), alignment=TA_RIGHT),
                P(display, fontSize=7, fontName='Courier', textColor=fc, leading=10)
            ])

        if len(lines) > 80:
            yaml_rows.append([
                P('...', fontSize=6, fontName='Courier', textColor=C_GREY, alignment=TA_RIGHT),
                P(f'... {len(lines)-80} lignes supplementaires ...',
                  fontSize=7, fontName='Courier', textColor=C_GREY)
            ])

        yaml_tbl = Table(yaml_rows, colWidths=[9*mm,W-9*mm])
        yaml_tbl.setStyle(TableStyle([
            ('BACKGROUND',(0,0),(-1,-1),C_YAML_BG),
            ('LEFTPADDING',(0,0),(0,-1),5),('RIGHTPADDING',(0,0),(0,-1),4),
            ('LEFTPADDING',(1,0),(1,-1),7),('RIGHTPADDING',(1,0),(1,-1),6),
            ('TOPPADDING',(0,0),(-1,-1),2),('BOTTOMPADDING',(0,0),(-1,-1),2),
            ('VALIGN',(0,0),(-1,-1),'TOP'),
            ('LINEAFTER',(0,0),(0,-1),0.5,colors.HexColor('#21262D')),
        ]))
        story.append(yaml_tbl)
        story.append(Spacer(1,6*mm))

    # ── 5. AMELIORATIONS ──
    if ia_eval:
        before = ia_eval.get('scores_before') or {}
        after  = ia_eval.get('scores_after')  or {}
        if before or after:
            section_title('5','Améliorations apportées par le MoE')
            dims = [
                ('Design','design',C_PURPLE),
                ('Security','security',C_ORANGE),
                ('BIAT Policy','chairman',C_TEAL),
            ]
            rows = [[TH('Dimension'),TH('Avant',TA_CENTER),TH('Après',TA_CENTER),
                     TH('Gain',TA_CENTER),TH('Statut',TA_CENTER)]]
            for label, key, ec in dims:
                b = before.get(key)
                a = after.get(key) or ia_eval.get(f'{key}_score')
                if b is not None or a is not None:
                    gain = int(a or 0)-int(b or 0) if b is not None and a is not None else None
                    gain_txt = f'+{gain}' if gain and gain>0 else (str(gain) if gain is not None else '—')
                    stat_txt = 'Ameliore' if gain and gain>0 else ('Stable' if gain==0 else '—')
                    gc = C_GREEN if gain and gain>0 else C_GREY
                    rows.append([
                        TD(label, fc=ec, bold=True, fs=8.5),
                        TD(f'{b}/100' if b is not None else '—', fc=C_GREY2, align=TA_CENTER),
                        TD(f'{a}/100' if a is not None else '—', fc=_sc(a), bold=True, align=TA_CENTER),
                        TD(gain_txt, fc=gc, bold=True, align=TA_CENTER),
                        TD(stat_txt, fc=gc, align=TA_CENTER),
                    ])
            t = Table(rows, colWidths=[42*mm,30*mm,30*mm,24*mm,45*mm])
            t.setStyle(TableStyle(HEADER_ROW + BASE_TABLE + [('ALIGN',(1,0),(-1,-1),'CENTER')]))
            story.append(t)
            story.append(Spacer(1,6*mm))

    # ── FOOTER ──
    story.append(Spacer(1,4*mm))
    story.append(HRFlowable(width='100%', thickness=0.5, color=C_LINE2, spaceAfter=3*mm))
    story.append(Table([[
        P('<b>BIAT AI Governance Platform</b>',
          fontSize=7, textColor=C_PURPLE, fontName='Helvetica-Bold'),
        P(f'Audit #{audit_id}  —  {safe(spec_id, maxlen=40)}',
          fontSize=7, textColor=C_GREY, fontName='Helvetica', alignment=TA_CENTER),
        P(f'Genere le {datetime.now().strftime("%d/%m/%Y  %H:%M")}',
          fontSize=7, textColor=C_GREY, fontName='Helvetica', alignment=TA_RIGHT),
    ]], colWidths=[W*0.33,W*0.34,W*0.33],
    style=[
        ('LEFTPADDING',(0,0),(-1,-1),0),('RIGHTPADDING',(0,0),(-1,-1),0),
        ('TOPPADDING',(0,0),(-1,-1),0),('BOTTOMPADDING',(0,0),(-1,-1),4),
        ('VALIGN',(0,0),(-1,-1),'MIDDLE'),
    ]))
    story.append(Spacer(1,2*mm))
    story.append(Table([['']], colWidths=[W],
        style=[('BACKGROUND',(0,0),(-1,-1),C_PURPLE),
               ('ROWHEIGHTS',(0,0),(-1,-1),2)]))

    doc.build(story)
    return buf.getvalue()       