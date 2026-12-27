"""Facility tables in, MST tables out. Weights are Haversine km; algorithms are in mst_core."""
from itertools import combinations, repeat

import pandas as pd

from src.mst_core import (
    EARTH_KM,  # noqa: F401  re-exported
    DisjointSetUnion,
    PrimState,
    haversine_km,
    iter_edges,
    kruskal_steps,
    prim_steps,
)

REQUIRED = {'facility_id','facility_name','facility_type','latitude','longitude'}

def load_facilities(path):
    df=pd.read_csv(path)
    missing=REQUIRED-set(df.columns)
    if missing: raise ValueError(f'Missing columns: {sorted(missing)}')
    for c in ['latitude','longitude']: df[c]=pd.to_numeric(df[c],errors='coerce')
    if df[['latitude','longitude']].isna().any().any(): raise ValueError('Missing or invalid coordinates; review data first.')
    if (~df.latitude.between(-90,90)).any() or (~df.longitude.between(-180,180)).any(): raise ValueError('Out-of-range coordinates found.')
    if df.facility_id.duplicated().any(): raise ValueError('Duplicate facility IDs found.')
    return df.reset_index(drop=True)

def build_complete_edges(nodes):
    rows=[]; r=nodes.to_dict('records')
    for i,j in combinations(range(len(r)),2):
        a,b=r[i],r[j]
        rows.append({'u':a['facility_id'],'v':b['facility_id'],'u_name':a['facility_name'],'v_name':b['facility_name'],'u_type':a['facility_type'],'v_type':b['facility_type'],'weight_km':haversine_km(a['latitude'],a['longitude'],b['latitude'],b['longitude'])})
    return pd.DataFrame(rows,columns=['u','v','u_name','v_name','u_type','v_type','weight_km'])

MST_COLUMNS = ['u', 'v', 'u_name', 'v_name', 'u_type', 'v_type', 'weight_km']


def _sorted_table(edges):
    """Same order as sorting Edge objects: weight, smaller endpoint, larger endpoint."""
    u, v = edges.u.astype(str), edges.v.astype(str)
    ordered = u <= v
    keys = pd.DataFrame({'weight': edges.weight_km, 'low': u.where(ordered, v), 'high': v.where(ordered, u)})
    order = keys.reset_index(drop=True).sort_values(['weight', 'low', 'high'], kind='mergesort').index
    return edges.iloc[order]


class _EdgeTable:
    """Feeds a table to the algorithms and looks up its rows again for the result.

    Whole columns are read at once, and edges carry only their row number, because building
    an object per row is several times slower on the full 786,885-edge graph.
    """

    def __init__(self, table):
        if table.weight_km.isna().any():
            raise ValueError('Every edge needs a valid weight.')
        self.columns = [table[name].tolist() for name in MST_COLUMNS]

    def edges(self):
        u, v, *_, weight = self.columns
        return iter_edges(zip(weight, u, v, repeat(None)))

    def row(self, edge, source):
        """The edge as a table row, written in the direction it was used."""
        u, v, u_name, v_name, u_type, v_type, weight = (column[edge.index] for column in self.columns)
        if source == u:
            return (u, v, u_name, v_name, u_type, v_type, weight)
        return (v, u, v_name, u_name, v_type, u_type, weight)


def _decision(row, **extra):
    u, v, u_name, v_name, _, _, weight = row
    return {'u': u, 'v': v, 'u_name': u_name, 'v_name': v_name, 'weight_km': float(weight), **extra}


def _collect(steps, row_of, reason, track_decisions):
    chosen, accepted, rejected = [], [], []
    for step in steps:
        if step.accepted:
            row = row_of(step)
            chosen.append(row)
            if track_decisions:
                accepted.append(_decision(row, step=len(chosen)))
        elif track_decisions:
            rejected.append(_decision(row_of(step), reason=reason))
    tree = pd.DataFrame(chosen, columns=MST_COLUMNS)
    return tree, float(tree.weight_km.sum()), {'accepted': accepted, 'rejected': rejected}


def prim_mst(nodes, edges, track_decisions=False):
    """Minimum spanning tree with Prim's algorithm, grown from the first facility."""
    ids = nodes.facility_id.tolist()
    table, state = _EdgeTable(edges), PrimState()
    steps = prim_steps(ids, table.edges(), state, start=ids[0] if ids else None)
    tree, total, decisions = _collect(
        steps, lambda step: table.row(step.edge, step.source),
        'Rejected: Target vertex is already in the visited set.', track_decisions)
    if len(state.components) > 1:
        raise ValueError('Graph is disconnected.')
    return (tree, total, decisions) if track_decisions else (tree, total)


def kruskal_mst(nodes, edges, track_decisions=False):
    """Minimum spanning tree with Kruskal's algorithm.

    With `track_decisions`, every remaining edge is checked too, so all rejections are listed.
    """
    table, dsu = _EdgeTable(_sorted_table(edges)), DisjointSetUnion(nodes.facility_id)
    steps = kruskal_steps(table.edges(), dsu, stop_when_complete=not track_decisions)
    tree, total, decisions = _collect(
        steps, lambda step: table.row(step.edge, step.edge.u),
        "Rejected: Adding edge would close a cycle in Kruskal's spanning forest.", track_decisions)
    if dsu.num_components > 1:
        raise ValueError('Could not construct spanning tree.')
    return (tree, total, decisions) if track_decisions else (tree, total)
