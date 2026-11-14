"""Aggregate the exact tail64 census without treating a finite-T fallback as coverage.

Program-wide flat/global guarantees are ANDs over their pending components.
Word incidences and distinct PID counts remain separate. This tool only reads
the census SQLite file; it does not alter solver code or evaluator snapshots.
"""
import argparse
from array import array
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import struct


ROOT = Path(__file__).resolve().parent
SPAN = 1 << 25
START = (1 << 64)-SPAN
STOP = 1 << 64
KINDS = ('NONE_FOUND', 'TOTAL_FLOW', 'CORE_BOUNDED', 'RATE', 'LADDER')
_PRESENT, _FLAT, _GLOBAL, _SCOPED = 1, 2, 4, 8


def signature_class(ids, flags):
    """Return one exclusive PID bucket; None means an unclassified component.

    A scoped flat component plus a global nonflat component supplies neither
    whole-program guarantee. Such a mixture is counted separately as a hybrid.
    """
    if not ids or len(set(ids)) != len(ids):
        raise ValueError('pending signature must contain distinct word IDs')
    if any(identifier <= 0 or identifier >= len(flags) for identifier in ids):
        raise ValueError('signature references an unknown word ID')
    if any(not flags[identifier] & _PRESENT for identifier in ids):
        return None
    flat = all(flags[identifier] & _FLAT for identifier in ids)
    global_proof = all(flags[identifier] & _GLOBAL for identifier in ids)
    componentwise = all(flags[identifier] & (_FLAT | _GLOBAL) for identifier in ids)
    group = ('BOTH' if flat and global_proof else 'ACCELERATION_ONLY' if flat else
             'GLOBAL_DECISION_ONLY' if global_proof else 'GENERAL_FINITE_T')
    return group, componentwise and not (flat or global_proof)


def word_group(kind, flat, global_proof):
    if kind not in range(len(KINDS)) or bool(global_proof) != (kind in (1, 2)):
        raise ValueError('invalid or inconsistent numeric certificate')
    if flat and kind == 0:
        raise ValueError('flat admission requires a numeric certificate')
    return ('FLAT_GLOBAL' if flat and global_proof else 'FLAT_SCOPED' if flat else
            'GENERAL_GLOBAL' if global_proof else 'GENERAL_SCOPED' if kind in (3, 4)
            else 'GENERAL_NO_DOMAIN_FOUND')


def signature_guarantees(ids, domain_flags, control_flags):
    """Three-valued whole-program flags; a global proof needs no control graph."""
    if not ids or len(set(ids)) != len(ids):
        raise ValueError('pending signature must contain distinct word IDs')
    if any(i <= 0 or i >= len(domain_flags) or i >= len(control_flags) for i in ids):
        raise ValueError('signature references an unknown word ID')
    if any(domain_flags[i] & _PRESENT and not domain_flags[i] & _GLOBAL for i in ids):
        global_proof = False
    else:
        global_proof = True if all(domain_flags[i] & _PRESENT for i in ids) else None
    if (any(control_flags[i] & _PRESENT and not control_flags[i] & _FLAT for i in ids) or
            any(domain_flags[i] & _PRESENT and not domain_flags[i] & (_GLOBAL | _SCOPED) for i in ids)):
        flat = False
    else:
        flat = True if all(control_flags[i] & _PRESENT for i in ids) else None
    union = (True if flat is True or global_proof is True else
             False if flat is False and global_proof is False else None)
    return flat, global_proof, union


def rejection_reason(kind, flat, label, reason, all_clocks):
    if flat:
        return 'ADMITTED'
    if kind == 0:
        return 'NO_NUMERIC_DOMAIN_FOUND'
    if label == 'DEFERRED':
        return reason or 'CONTROL_DEFERRED_UNSPECIFIED'
    if label == 'CLOSED_NONFLAT':
        return 'NONFLAT_CONTROL'
    if not all_clocks:
        return 'CYCLE_READER_UNCERTIFIED'
    return 'FLAT_FULL_STATE_UNAVAILABLE'


def _add(counters, axis, value, weights):
    for label, weight in weights.items():
        counters[label][axis][str(value)] += weight


def analyze(database):
    database = Path(database).resolve()
    with sqlite3.connect(database.as_uri()+'?mode=ro', uri=True) as db:
        # One read transaction gives a coherent snapshot if an enumerator or
        # classifier is still appending to this census database.
        db.execute('BEGIN')
        metadata = dict(db.execute('SELECT key,value FROM metadata'))
        if (metadata.get('format') != 'pid-l0-u64-tail-v1' or
                metadata.get('start_inclusive') != str(START) or
                metadata.get('stop_exclusive') != str(STOP)):
            raise ValueError('not the fixed tail64 census format/universe')
        position = observed = complete = pending = partial = unsupported = 0
        continuous = True
        chunks = 0
        for offset, count, raw in db.execute('SELECT offset,count,report_json FROM chunks ORDER BY offset'):
            if count <= 0 or offset < 0 or offset+count > SPAN or offset < position:
                raise ValueError('invalid or overlapping census chunk')
            continuous &= offset == position
            position = offset+count
            observed += count
            chunks += 1
            report = json.loads(raw)
            if report['offset'] != offset or report['count'] != count:
                raise ValueError('chunk header/report mismatch')
            if report['complete']+report['incomplete'] != count:
                raise ValueError('invalid chunk coverage total')
            complete += report['complete']
            pending += report['incomplete']
            partial += report['partial']
            unsupported += report['no_supported_parts']
        if pending != partial+unsupported:
            raise ValueError('inconsistent pending program partition')
        full = continuous and observed == SPAN and position == SPAN
        last_word, words, occurrences, incidences = db.execute(
            'SELECT COALESCE(MAX(id),0),COUNT(*),COALESCE(SUM(weight_occurrences),0),'
            'COALESCE(SUM(pid_weight),0) FROM pending_words').fetchone()
        flags = bytearray(last_word+1)
        domain_flags = bytearray(last_word+1)
        domain_kinds = bytearray((255,))*(last_word+1)
        reasons = array('B', [0])*(last_word+1)
        reason_ids = {}
        counter_sets = {label: {axis: Counter() for axis in (
            'group','provider','control','primary_reason','topology',
            'deltas','mutable_guards','return_scc_max','ordinary_scc_max')}
            for label in ('distinct_words','component_occurrences','pid_word_incidences')}
        classified = 0
        cold_total = cold_max = 0
        domain_counters = {label: {axis: Counter() for axis in (
            'provider','topology','deltas','mutable_guards','return_scc_max',
            'ordinary_scc_max','d1_banks','provider_topology','provider_delta_bucket')}
            for label in ('distinct_words','component_occurrences','pid_word_incidences')}
        has_domains = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='word_domains'").fetchone()
        domain_query = ('SELECT p.id,p.ndeltas,p.weight_occurrences,p.pid_weight,'
                        'd.proof_kind,d.global_proof,d.topology_json FROM pending_words p '
                        'JOIN word_domains d ON d.word_id=p.id ORDER BY p.id') if has_domains else (
                        'SELECT p.id,p.ndeltas,p.weight_occurrences,p.pid_weight,'
                        'c.proof_kind,c.global_proof,c.topology_json FROM pending_words p '
                        'JOIN word_classes c ON c.word_id=p.id ORDER BY p.id')
        domain_words = 0
        for identifier,deltas,occurrence,incidence,kind,global_proof,raw_topo in db.execute(domain_query):
            word_group(kind,False,global_proof)  # validates kind and global scope
            domain_flags[identifier] = _PRESENT | (_GLOBAL if global_proof else 0) | (_SCOPED if kind in (3,4) else 0)
            domain_kinds[identifier] = kind
            weights=dict(distinct_words=1,component_occurrences=occurrence,pid_word_incidences=incidence)
            topo=json.loads(raw_topo)
            features=dict(provider=KINDS[kind],topology=topo['broad'],deltas=deltas,
                mutable_guards=bool(topo['mutable_guards']),
                return_scc_max=max(topo.get('delta_scc_sizes',()),default=0),
                ordinary_scc_max=max(topo.get('ordinary_scc_sizes',()),default=0),
                d1_banks=','.join(topo['d1_banks']) if topo['d1_banks'] is not None else 'not-D1',
                provider_topology=KINDS[kind]+'|'+topo['broad'],
                provider_delta_bucket=KINDS[kind]+'|'+('1' if deltas==1 else '2' if deltas==2 else '3-4' if deltas<=4 else '5+'))
            for axis,value in features.items():
                _add(domain_counters,axis,value,weights)
            domain_words += 1
        sql = ('SELECT p.id,p.ndeltas,p.weight_occurrences,p.pid_weight,'
               'c.proof_kind,c.flat,c.global_proof,c.control_label,c.control_reason,'
               'c.all_clocks,c.topology_json,c.cold_ns FROM pending_words p '
               'JOIN word_classes c ON c.word_id=p.id ORDER BY p.id')
        for identifier, deltas, occurrence, incidence, kind, flat, global_proof, label, reason, clocks, raw_topo, cold in db.execute(sql):
            if flat not in (0, 1) or global_proof not in (0, 1):
                raise ValueError('invalid admission bits')
            group = word_group(kind, flat, global_proof)
            if domain_flags[identifier] and domain_kinds[identifier] != kind:
                raise ValueError('domain/control numeric proof conflict')
            topo = json.loads(raw_topo)
            reason = rejection_reason(kind, flat, label, reason, clocks)
            rid = reason_ids.setdefault(reason, len(reason_ids)+1)
            if rid > 255:
                raise ValueError('too many bounded reason categories')
            flags[identifier] = _PRESENT | (_FLAT if flat else 0) | (_GLOBAL if global_proof else 0) | (_SCOPED if kind in (3, 4) else 0)
            reasons[identifier] = rid
            weights = dict(distinct_words=1,component_occurrences=occurrence,pid_word_incidences=incidence)
            features = dict(group=group,provider=KINDS[kind],control=label,primary_reason=reason,
                            topology=topo['broad'],deltas=deltas,
                            mutable_guards=bool(topo['mutable_guards']),
                            return_scc_max=max(topo.get('delta_scc_sizes',()),default=0),
                            ordinary_scc_max=max(topo.get('ordinary_scc_sizes',()),default=0))
            for axis, value in features.items():
                _add(counter_sets,axis,value,weights)
            classified += 1
            cold_total += cold
            cold_max = max(cold_max,cold)
        program = Counter()
        program_reasons = Counter()
        guarantee_states = {axis: Counter() for axis in ('acceleration','global_decision','union')}
        requests = bytearray(last_word+1)
        hybrid = sig_count = signature_weight = 0
        missing = 0
        inverse_reasons = {v:k for k,v in reason_ids.items()}
        for raw, weight in db.execute('SELECT key,weight FROM signatures'):
            if len(raw)%4 or not raw or weight <= 0:
                raise ValueError('invalid pending signature')
            ids = tuple(v[0] for v in struct.iter_unpack('<I',raw))
            acceleration,global_proof,union_proof = signature_guarantees(ids,domain_flags,flags)
            for axis,answer in zip(('acceleration','global_decision','union'),(acceleration,global_proof,union_proof)):
                guarantee_states[axis]['UNKNOWN' if answer is None else 'TRUE' if answer else 'FALSE'] += weight
            if union_proof is None:
                for identifier in ids:
                    if not flags[identifier] & _PRESENT:
                        requests[identifier] = 1
            result = signature_class(ids, flags)
            signature_weight += weight
            sig_count += 1
            if result is None:
                missing += weight
                continue
            group, mixed = result
            program[group] += weight
            hybrid += weight*mixed
            blocked = sorted({inverse_reasons[reasons[i]] for i in ids if not flags[i] & _FLAT})
            program_reasons[' + '.join(blocked) if blocked else 'ADMITTED'] += weight
        if signature_weight != pending:
            raise ValueError('signature weights differ from pending PID count')
        if sum(program.values())+missing != pending:
            raise ValueError('program coverage partition failed')
        all_classified = classified == words and missing == 0
        accelerated = program['BOTH']+program['ACCELERATION_ONLY']
        decided = program['BOTH']+program['GLOBAL_DECISION_ONLY']
        union = accelerated+decided-program['BOTH']
        # Exact complements only exist after all signatures are classified.
        remainder = {name:None if guarantee_states[axis]['UNKNOWN'] else guarantee_states[axis]['FALSE']
            for name,axis in (('without_acceleration','acceleration'),('without_global_decision','global_decision'),('without_either_guarantee','union'))}
        accelerated=guarantee_states['acceleration']['TRUE']
        decided=guarantee_states['global_decision']['TRUE']
        union=guarantee_states['union']['TRUE']
        return dict(format='tail64-topology-coverage-report-v1',
            created_utc=datetime.now(timezone.utc).isoformat(),
            status='PASS' if full and all_classified else 'PARTIAL',
            source=str(database),census_identity=metadata.get('identity'),
            universe=dict(start_inclusive=str(START),stop_exclusive=str(STOP),size=SPAN),
            full_enumeration=full,all_pending_words_classified=all_classified,
            all_pending_numeric_domains_classified=domain_words==words,
            chunks=chunks,observed_pid=observed,legacy_complete=complete,
            legacy_pending=pending,legacy_partial=partial,legacy_no_supported_part=unsupported,
            legacy_pending_percent=None if not observed else 100*pending/observed,
            pending_words=words,pending_component_occurrences=occurrences,
            pending_pid_word_incidences=incidences,classified_words=classified,
            numeric_domain_words=domain_words,
            signature_count=sig_count,unclassified_pending_pid=missing,
            pending_pid_partition=dict(program),componentwise_hybrid_pid=hybrid,
            observed_new_acceleration_pid=accelerated,observed_new_global_decision_pid=decided,
            observed_new_union_pid=union,exact_remainders=remainder,
            program_guarantee_states=guarantee_states,
            union_control_requests_count=sum(requests),
            _union_control_requests=[i for i,value in enumerate(requests) if value],
            pending_pid_flat_blockers=dict(program_reasons),word_axes=counter_sets,
            numeric_domain_axes=domain_counters,
            classification_word_elapsed_ns_sum=cold_total,classification_max_word_ns=cold_max,
            source_metadata=metadata,
            semantics='Program Flat/global flags are AND over pending Words. '
              'The union is OR of those program guarantees. Hybrid componentwise '
              'coverage is not promoted to a whole-program guarantee. Word incidence '
              'counts overlap across PID; only signature weights count distinct PID. '
              'NONE_FOUND/DEFERRED are analysis outcomes, not difficulty lower bounds. '
              'A partial census is never extrapolated to the requested universe.')


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--union-requests',type=Path,
                        help='write unresolved control Word IDs needed to decide the program union')
    args=parser.parse_args(argv)
    output=args.output.resolve()
    output.relative_to(ROOT)
    if output == args.database.resolve():
        raise ValueError('report cannot overwrite database')
    report=analyze(args.database)
    requests=report.pop('_union_control_requests')
    if args.union_requests is not None:
        target=args.union_requests.resolve()
        target.relative_to(ROOT)
        if target==args.database.resolve() or target==output:
            raise ValueError('request list cannot overwrite report/database')
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_text(json.dumps(dict(format='tail64-control-requests-v1',word_ids=requests))+'\n',encoding='utf-8')
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(json.dumps(report,indent=2,sort_keys=True)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k not in ('source_metadata','word_axes','numeric_domain_axes')},indent=2))
    return report


if __name__=='__main__':
    main()
