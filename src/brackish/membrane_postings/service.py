from collections import Counter, defaultdict
from .contracts import Candidate, bm25, content, rank_fuse, reachable, text_counts
from ..cartridge_message.contracts import words
from ..cartridge_message.service import eligible_terms


def universe(view, request, groups):
    for entry in view.records:
        if entry['kind'] != 'cartridge' or not reachable(entry, request) or entry['id'] in view.masked:
            continue
        allowed = entry.get('groups', ())
        if allowed and not set(allowed).intersection(groups):
            continue
        yield entry


def query_terms(request):
    included, excluded = eligible_terms(request)
    include = set(text_counts(' '.join(included)))
    exclude = set(text_counts(' '.join(excluded)))
    return include - exclude, exclude


def postings(entries, banned):
    by_id = {}
    keyword_index = defaultdict(dict)
    lengths = {}
    for entry in entries:
        counts = text_counts(content(entry))
        if banned & counts.keys():
            continue
        identity = entry['id']
        by_id[identity] = entry
        lengths[identity] = sum(counts.values())
        for word, count in counts.items():
            keyword_index[word][identity] = count
    return by_id, keyword_index, lengths


def lexical(entries, query, banned):
    index, inverted, lengths = postings(entries, banned)
    if not query or not lengths:
        return []
    mean_length = sum(lengths.values()) / len(lengths)
    frequencies = {term: len(inverted.get(term, {})) for term in query}
    matches = defaultdict(set)
    for term in query:
        for identity in inverted.get(term, {}):
            matches[identity].add(term)
    result = []
    for identity, on in matches.items():
        bag = text_counts(content(index[identity]))
        score = bm25(sorted(on), bag, frequencies, len(lengths), mean_length)
        result.append(Candidate(index[identity], score, ('postings',), frozenset(on)))
    return sorted(result, key=lambda hit: (-hit.strength, hit.identity))


def fuse(lists):
    # Preserve rank rather than combining incompatible scores.
    details = {hit.identity: hit.row for hits in lists.values() for hit in hits}
    evidence = defaultdict(set)
    for hits in lists.values():
        for hit in hits:
            evidence[hit.identity].update(hit.terms)
    fused = rank_fuse({source: (hit.identity for hit in hits) for source, hits in lists.items()})
    return sorted((Candidate(details[identity], score, channels, frozenset(evidence[identity]))
                   for identity, (score, channels) in fused.items()), key=lambda x: (-x.strength, x.identity))


def aliases(view, request, included, groups):
    options = defaultdict(list)
    for entry in view.records:
        if entry['kind'] != 'alias' or not reachable(entry, request):
            continue
        if entry.get('groups') and not set(entry['groups']).intersection(groups):
            continue
        if entry.get('target') in view.masked:
            continue
        for surface in entry.get('terms', ()):
            signature = tuple(words(surface))
            if signature:
                options[signature].append(entry)
    spans = []
    expanded = set(included)
    from ..cartridge_message.contracts import tokenize
    terms = tokenize(request.text)
    raw = tuple(term.value for term in terms)
    sources = set()
    lengths = sorted({len(name) for name in options}, reverse=True)
    cursor = 0
    while cursor < len(terms):
        for length in lengths:
            window = terms[cursor:cursor + length]
            rules = options.get(raw[cursor:cursor + length], ())
            if len(window) != length or not rules or any(term.excluded for term in window):
                continue
            scoped = [row for row in rules if row['scope'] == request.scope]
            winners = scoped or rules
            targets = {row['target'] for row in winners}
            if len(targets) != 1:
                spans.append({'start': window[0].start, 'end': window[-1].end, 'reason': 'ambiguous_alias'})
                break
            target = next(iter(targets))
            expanded.add(target.casefold())
            sources.add(target)
            spans.append({'start': window[0].start, 'end': window[-1].end, 'target': target})
            cursor += length - 1
            break
        cursor += 1
    return expanded, sources, spans


def retrieve(view, request, groups):
    query, banned = query_terms(request)
    expanded, identities, spans = aliases(view, request, query, groups)
    rows = tuple(universe(view, request, groups))
    by_label = lexical(rows, expanded - banned, banned)
    exact = [Candidate(row, 1.0, ('nameplate',), frozenset((row['id'].casefold(),)))
             for row in rows if row['id'] in identities and not banned.intersection(text_counts(content(row)))]
    return fuse({'part-label': exact, 'description': by_label}), {'rewrites': spans}


def recall_channel_receipt(candidates, view):
    sources = Counter()
    admission_pairs = set()
    for hit in candidates:
        for channel in hit.channels:
            channel_key = (hit.identity, channel)
            if channel_key in admission_pairs:
                continue
            admission_pairs.add(channel_key)
            sources[channel] += 1
    facets = {}
    for hit in candidates:
        attributes = hit.row.get('attributes', {})
        connection = attributes.get('connector')
        if isinstance(connection, str):
            facets.setdefault('connector', set()).add(connection)
        cell_vendor = attributes.get('vendor')
        if isinstance(cell_vendor, str):
            facets.setdefault('vendor', set()).add(cell_vendor)
    return {'view_generation':view.generation, 'source_counts':dict(sorted(sources.items())),
            'facet_cardinality':{key:len(values) for key,values in sorted(facets.items())}}
