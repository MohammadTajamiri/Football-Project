"""Interactive views for the player ratings built in PlayerEDA_refactored.ipynb.

Usage in the notebook:
    import player_dashboards as pdash
    pdash.dashboard(table, scores=[...], name="Midfielders")      # one attribute, every player as a dot
    pdash.player_card("Declan Rice", table, scores=[...])          # one player, all his scores by season
    pdash.compare_dashboard(league_ratings)                        # up to 4 players x 4 attributes over seasons

If a chart stays blank inside a dashboard in VS Code, set:
    pdash.RENDERER = "notebook_connected"
"""
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import ipywidgets as widgets
from IPython.display import display, clear_output

RENDERER = None

# Dark theme to match VS Code dark
T = dict(surface="#191919", text="#efefef", muted="#9c9c9c", grid="#303030", axis="#474747",
         dot="#338ced", highlight="#e76624")
SEASON_COLORS = ["#1757ac", "#2370cd", "#338ced", "#6aabf1", "#9dc8f7"]   # oldest -> newest
PLAYER_COLORS = ["#338ced", "#e76624", "#00a888", "#d28e05"]              # player 1-4
ATTR_DASHES   = ["solid", "dash", "dot", "dashdot"]                        # attribute 1-4
ATTR_SYMBOLS  = ["circle", "square", "diamond", "triangle-up"]             # attribute 1-4
LABELS = {"season": "Season", "team": "Team", "role": "Role", "minutes_played": "Minutes"}
INFO_COLS = ["player", "season", "team", "role", "minutes_played"]
NONE = "—"
SETS = {"(all)": "vs all outfield players", "(position)": "within his own position"}


# ---------------------------------------------------------------- shared helpers
def style_fig(fig, title, height):
    fig.update_layout(
        paper_bgcolor=T["surface"], plot_bgcolor=T["surface"], height=height,
        font=dict(family="system-ui, -apple-system, Segoe UI, sans-serif", size=13, color=T["text"]),
        title=dict(text=title, x=0.01, y=0.98, yanchor="top", font=dict(size=16)),
        margin=dict(l=80, r=30, t=85, b=55),
        legend=dict(orientation="h", x=0, y=1.01, yanchor="bottom", font=dict(color=T["muted"])),
        hoverlabel=dict(bgcolor="#262626", bordercolor=T["axis"], font=dict(color=T["text"], size=13)))
    for update in (fig.update_xaxes, fig.update_yaxes):
        update(gridcolor=T["grid"], linecolor=T["axis"], zeroline=False,
               tickfont=dict(color=T["muted"]), title_font=dict(color=T["muted"]))
    return fig


def find_player(name, df):
    """Rows of one player: exact name first, then a unique partial match (case doesn't matter)."""
    exact = df[df["player"].str.lower() == name.strip().lower()]
    if len(exact):
        return exact
    hits = df[df["player"].str.contains(name.strip(), case=False, na=False, regex=False)]
    names = sorted(hits["player"].unique())
    if not names:
        print(f"No player matching '{name}'.")
        return None
    if len(names) > 1:
        print(f"'{name}' matches several players: {', '.join(names)}")
        return None
    return hits


def _float_scores(df, scores):
    df = df.copy()
    scores = [s for s in scores if s in df.columns]
    df[scores] = df[scores].astype(float)
    return df, scores


# ---------------------------------------------------------------- player card
def card_figure(rows, scores):
    scores = [s for s in scores if s in rows.columns]
    rows = rows.sort_values("season")
    n = len(rows)
    colors = ([T["dot"]] if n == 1 else
              [SEASON_COLORS[int(k)] for k in np.linspace(0, len(SEASON_COLORS) - 1, n).round()])

    fig = go.Figure()
    xs, ys = [], []                       # grey line from lowest to highest season
    for s in scores:
        xs += [rows[s].min(), rows[s].max(), None]
        ys += [s, s, None]
    fig.add_trace(go.Scatter(x=xs, y=ys, mode="lines", line=dict(color=T["axis"], width=2),
                             hoverinfo="skip", showlegend=False))
    for color, (_, r) in zip(colors, rows.iterrows()):
        extra = [r["season"], r.get("role", ""), r.get("minutes_played", np.nan)]
        fig.add_trace(go.Scatter(
            x=r[scores].astype(float).values, y=scores, mode="markers", name=str(r["season"]),
            marker=dict(size=14, color=color, line=dict(width=2, color=T["surface"])),
            customdata=[extra] * len(scores),
            hovertemplate="<b>%{y}: %{x:.0f}</b><br>%{customdata[0]} · %{customdata[1]}"
                          " · %{customdata[2]:,.0f} min<extra></extra>"))

    fig.add_vline(x=50, line=dict(color=T["axis"], width=1, dash="dot"))
    fig.update_xaxes(range=[-3, 103], dtick=25, title_text="score (1-99)")
    fig.update_yaxes(categoryorder="array", categoryarray=scores[::-1], showgrid=False)
    return style_fig(fig, f"{rows['player'].iloc[0]}: scores by season", height=90 + 48 * len(scores))


def player_card(name, df, scores, chart=True):
    """Summary line, a shaded table of his scores per season and (optionally) a dot chart."""
    df, scores = _float_scores(df, scores)
    rows = find_player(name, df)
    if rows is None:
        return
    rows = rows.sort_values("season")
    info = [c for c in ["season", "team", "role", "minutes_played"] if c in rows.columns]

    roles = " / ".join(rows["role"].astype(str).unique()) if "role" in rows else ""
    mins = f"{rows['minutes_played'].sum():,.0f} minutes" if "minutes_played" in rows else ""
    print(" | ".join(p for p in [rows["player"].iloc[0], roles, f"{len(rows)} seasons", mins] if p))

    table = rows[info + scores].set_index("season").rename(columns=LABELS)
    styled = (table.style
                   .background_gradient(cmap="Blues", subset=scores, vmin=0, vmax=100)
                   .format("{:.0f}", subset=scores, na_rep="–"))
    if "Minutes" in table:
        styled = styled.format("{:,.0f}", subset=["Minutes"])
    display(styled)
    if chart:
        card_figure(rows, scores).show(renderer=RENDERER)


# ---------------------------------------------------------------- one-axis dashboard
def _hover_template(cols, feat, scores):
    i = {c: k for k, c in enumerate(cols)}
    head = " · ".join(f"%{{customdata[{i[c]}]}}" for c in ["season", "team", "role"] if c in i)
    if "minutes_played" in i:
        head += f" · %{{customdata[{i['minutes_played']}]:,.0f}} min"
    lines = []
    for s in scores:
        if s in i:
            line = f"{s}: %{{customdata[{i[s]}]:.0f}}"
            lines.append(f"<b>{line}</b>" if s == feat else line)     # chosen attribute in bold
    return (f"<b>%{{customdata[{i['player']}]}}</b><br>{head}<br><br>"
            + "<br>".join(lines) + "<extra></extra>")


def _swarm_offsets(values, bin_width=2.0):
    """Stack dots with (almost) the same score: 0, +1, -1, +2, -2 ..."""
    k = values.groupby(np.floor(values / bin_width)).cumcount().to_numpy()
    return np.where(k % 2 == 1, (k + 1) // 2, -(k // 2))


def strip_figure(d, feat, scores, highlight="", by_role=False, title=""):
    d = d.sort_values([feat, "player"]).copy()
    cols = [c for c in INFO_COLS + scores if c in d.columns]
    tmpl = _hover_template(cols, feat, scores)

    key = d["role"].astype(str) if by_role else pd.Series("all", index=d.index)
    groups = sorted(key.unique())
    d["_off"] = 0
    for g in groups:
        m = key == g
        d.loc[m, "_off"] = _swarm_offsets(d.loc[m, feat])
    half = int(d["_off"].abs().max()) + 1
    centers = {g: (len(groups) - 1 - n) * (2 * half + 1) for n, g in enumerate(groups)}
    d["_y"] = key.map(centers) + d["_off"]

    hi = d["player"].eq(highlight)
    rest, h = d[~hi], d[hi]

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=rest[feat], y=rest["_y"], mode="markers", name="players",
        marker=dict(size=10, color=T["dot"], opacity=0.9, line=dict(width=1.5, color=T["surface"])),
        customdata=rest[cols].to_numpy(), hovertemplate=tmpl))
    if len(h):
        fig.add_trace(go.Scatter(
            x=h[feat], y=h["_y"], mode="markers+text", name=highlight,
            text=h["season"].astype(str), textposition="top center", textfont=dict(color=T["text"], size=12),
            marker=dict(size=15, color=T["highlight"], line=dict(width=2, color=T["surface"])),
            customdata=h[cols].to_numpy(), hovertemplate=tmpl))

    for g in groups:                      # median of each row
        med = d.loc[key == g, feat].median()
        c = centers[g]
        fig.add_shape(type="line", x0=med, x1=med, y0=c - half, y1=c + half, layer="below",
                      line=dict(color=T["muted"], width=1, dash="dash"))
        fig.add_annotation(x=med, y=c + half, text=f"median {med:.0f}", showarrow=False,
                           yanchor="bottom", font=dict(color=T["muted"], size=11))

    fig.update_xaxes(title_text=feat, range=[-3, 103], dtick=10)
    fig.update_yaxes(range=[-half - 0.5, max(centers.values()) + half + 1.5], showgrid=False,
                     tickvals=list(centers.values()), ticktext=groups if by_role else None,
                     showticklabels=by_role)
    if by_role:
        for g in groups[1:]:
            fig.add_hline(y=centers[g] + half + 0.5, line=dict(color=T["grid"], width=1))
    fig.update_layout(hovermode="closest", showlegend=len(h) > 0)
    row_px = (2 * half + 1) * 13
    return style_fig(fig, title, height=min(1400, max(320, 160 + len(groups) * row_px)))


def dashboard(df, scores, name=""):
    """One attribute on one axis, every player-season as a dot. Hover a dot for all his scores."""
    df, scores = _float_scores(df, scores)
    seasons = sorted(df["season"].astype(str).unique())
    roles = sorted(df["role"].dropna().astype(str).unique())
    wide = {"description_width": "75px"}

    w_feat = widgets.Dropdown(options=scores, value=scores[0], description="Attribute",
                              style=wide, layout=widgets.Layout(width="230px"))
    w_season = widgets.Dropdown(options=["All"] + seasons, value=seasons[-1], description="Season",
                                style=wide, layout=widgets.Layout(width="200px"))
    w_role = widgets.Dropdown(options=["All"] + roles, value="All", description="Role",
                              style=wide, layout=widgets.Layout(width="230px"))
    w_split = widgets.Checkbox(value=False, description="One row per role", indent=False)
    w_min = widgets.IntSlider(value=0, min=0, max=int(df["minutes_played"].max()), step=90,
                              description="Min minutes", continuous_update=False,
                              style=wide, layout=widgets.Layout(width="330px"))
    w_player = widgets.Combobox(options=sorted(df["player"].unique()), placeholder="type a name",
                                description="Highlight", ensure_option=True, continuous_update=False,
                                style=wide, layout=widgets.Layout(width="300px"))
    w_top = widgets.Checkbox(value=False, description="Top 10 table", indent=False)
    out = widgets.Output()

    def draw(*_):
        feat = w_feat.value
        d = df[df["season"].astype(str).eq(w_season.value)] if w_season.value != "All" else df
        if w_role.value != "All":
            d = d[d["role"].astype(str) == w_role.value]
        d = d[d["minutes_played"] >= w_min.value].dropna(subset=[feat])
        title = " · ".join(p for p in [name, feat, w_season.value, w_role.value, f"{len(d)} players"] if p)
        with out:
            clear_output(wait=True)
            if d.empty:
                print("No players for these filters.")
                return
            strip_figure(d, feat, scores, w_player.value, w_split.value, title).show(renderer=RENDERER)
            if w_top.value:
                info = [c for c in INFO_COLS if c in d.columns]
                top = d.nlargest(10, feat)[info + [feat]].reset_index(drop=True)
                top.index = top.index + 1
                display(top)
            if w_player.value:
                player_card(w_player.value, df, scores)

    for w in (w_feat, w_season, w_role, w_split, w_min, w_player, w_top):
        w.observe(draw, names="value")
    display(widgets.VBox([widgets.HBox([w_feat, w_season, w_role, w_split]),
                          widgets.HBox([w_min, w_player, w_top]),
                          out]))
    draw()


# ---------------------------------------------------------------- comparison dashboard
def compare_figure(df, players, attrs, seasons, suffix):
    """One chart: colour = player, line style and marker shape = attribute."""
    fig = go.Figure()
    missing = []
    for i, p in enumerate(players):
        rows = df[(df["player"] == p) & df["season"].isin(seasons)].sort_values("season")
        for j, attr in enumerate(attrs):
            col = f"{attr} {suffix}"
            if col not in df or rows[col].isna().all():
                missing.append(f"{p}: no {col}")
                continue
            fig.add_trace(go.Scatter(
                x=rows["season"], y=rows[col], mode="lines+markers",
                name=attr, legendgroup=p, legendgrouptitle_text=p,
                line=dict(color=PLAYER_COLORS[i], width=2.5, dash=ATTR_DASHES[j]),
                marker=dict(size=10, color=PLAYER_COLORS[i], symbol=ATTR_SYMBOLS[j],
                            line=dict(width=1.5, color=T["surface"])),
                customdata=rows[["team", "role", "minutes_played"]].to_numpy(),
                hovertemplate="<b>" + p + "</b> · " + attr + ": <b>%{y:.0f}</b><br>%{x} · %{customdata[0]}"
                              " · %{customdata[1]} · %{customdata[2]:,.0f} min<extra></extra>"))

    fig.add_hline(y=50, line=dict(color=T["axis"], width=1, dash="dot"),
                  annotation_text="middle of the group", annotation_position="bottom left",
                  annotation_font_color=T["muted"])
    fig.update_xaxes(type="category", categoryorder="array", categoryarray=sorted(seasons), title_text="season")
    fig.update_yaxes(range=[0, 103], dtick=25, title_text="score (1-99)")
    fig = style_fig(fig, f"Player comparison · {SETS[suffix]} {suffix}", height=560)
    fig.update_layout(legend=dict(orientation="v", x=1.01, y=1, yanchor="top", groupclick="toggleitem",
                                  tracegroupgap=14, grouptitlefont=dict(color=T["text"], size=13)),
                      margin=dict(t=70, r=220))
    return fig, missing


def compare_dashboard(df, start_players=("Bruno Fernandes", "Rayan Cherki")):
    """Up to 4 players x 4 attributes over the seasons, from the league table with (all) and (position) columns."""
    df = df.copy()
    score_cols = [c for c in df.columns if c.endswith(" (all)") or c.endswith(" (position)")]
    df[score_cols] = df[score_cols].astype(float)
    attr_lists = {s: [c[: -len(s) - 1] for c in df.columns if c.endswith(" " + s)] for s in SETS}
    defaults = {"(all)": ["Dribbling", "Creating", "Shooting", "Progression"],
                "(position)": ["Overall", "Creating", "Shooting", "Goal threat"]}

    players = sorted(df["player"].unique())
    wide = {"description_width": "65px"}
    w_set = widgets.ToggleButtons(options=[(f"{v} {k}", k) for k, v in SETS.items()], value="(all)")
    w_players = [widgets.Combobox(options=players, placeholder="type a name", description=f"Player {i + 1}",
                                  ensure_option=True, continuous_update=False, style=wide,
                                  layout=widgets.Layout(width="270px")) for i in range(4)]
    for w, name in zip(w_players, start_players):
        if name in players:
            w.value = name
    w_attrs = [widgets.Dropdown(description=f"Attribute {i + 1}", style=wide,
                                layout=widgets.Layout(width="250px")) for i in range(4)]
    w_seasons = widgets.SelectMultiple(description="Seasons", style=wide,
                                       layout=widgets.Layout(width="230px", height="110px"))
    out = widgets.Output()

    chosen_players = lambda: [w.value for w in w_players if w.value]
    chosen_attrs = lambda: list(dict.fromkeys(w.value for w in w_attrs if w.value and w.value != NONE))

    def draw(*_):
        with out:
            clear_output(wait=True)
            ps, attrs, seasons = chosen_players(), chosen_attrs(), list(w_seasons.value)
            if not ps or not attrs or not seasons:
                print("Pick at least one player, one attribute and one season.")
                return
            fig, missing = compare_figure(df, ps, attrs, seasons, w_set.value)
            fig.show(renderer=RENDERER)
            if missing:
                print("Not rated (that attribute isn't part of his position's set, or no data):  "
                      + "  |  ".join(missing))

            cols = [f"{a} {w_set.value}" for a in attrs]
            rows = df[df["player"].isin(ps) & df["season"].isin(seasons)]
            rows = rows.assign(_order=rows["player"].map({p: i for i, p in enumerate(ps)}))
            table = (rows.sort_values(["_order", "season"])
                         .set_index(["player", "season"])[["team", "minutes_played"] + cols])
            table.columns = ["Team", "Minutes"] + attrs
            display(table.style.format("{:.0f}", subset=attrs, na_rep="–").format("{:,.0f}", subset=["Minutes"]))

            change = {}
            for p in ps:
                r = rows[rows["player"] == p].sort_values("season")
                change[p] = {}
                for a, c in zip(attrs, cols):
                    v = r[c].dropna()
                    change[p][a] = v.iloc[-1] - v.iloc[0] if len(v) >= 2 else np.nan
            print("Change from first to last selected season:")
            display(pd.DataFrame(change).T.style.format("{:+.0f}", na_rep="–"))

    def refresh_seasons(*_):
        seasons = sorted(df.loc[df["player"].isin(chosen_players()), "season"].unique())
        w_seasons.unobserve(draw, names="value")
        w_seasons.options = seasons
        w_seasons.value = tuple(seasons)
        w_seasons.observe(draw, names="value")
        draw()

    def refresh_attrs(change=None, redraw=True):
        opts = attr_lists[w_set.value]
        old = [w.value for w in w_attrs]
        for w in w_attrs:
            w.unobserve(draw, names="value")
        for i, w in enumerate(w_attrs):
            w.options = [NONE] + opts
            keep = old[i] if old[i] in opts else None
            want = defaults[w_set.value][i] if defaults[w_set.value][i] in opts else NONE
            w.value = keep or want
        for w in w_attrs:
            w.observe(draw, names="value")
        if redraw:
            draw()

    for w in w_players:
        w.observe(refresh_seasons, names="value")
    w_set.observe(refresh_attrs, names="value")
    for w in w_attrs:
        w.observe(draw, names="value")
    w_seasons.observe(draw, names="value")

    display(widgets.VBox([w_set,
                          widgets.HBox([widgets.VBox(w_players), widgets.VBox(w_attrs), w_seasons])]),
            out)
    refresh_attrs(redraw=False)
    refresh_seasons()
