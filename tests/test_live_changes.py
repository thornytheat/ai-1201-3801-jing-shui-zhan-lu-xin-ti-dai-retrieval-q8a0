from copy import deepcopy


def test_signed_glossary_entry_activates_only_after_published_change(desk, payload, principal, opening):
    original = desk.query(payload, principal)
    assert original['retrieval']['rewrites'][0]['target'] == 'cartridge-001'
    glossary = next(change for change in opening['changes'] if change['kind']=='alias')
    edited = deepcopy(glossary)
    edited['body']['terms'] = ['replacement-notation']
    desk.publish({'publication':'enable-new-spelling','expected_cursor':1,'changes':[edited]})
    old_spelling = desk.query(payload, principal)
    assert old_spelling['retrieval']['rewrites'] == []
    revised_message = dict(payload,text='replacement-notation',request_id='direct-rewrite')
    new_spelling = desk.query(revised_message, principal)
    assert new_spelling['retrieval']['rewrites'][0]['target'] == 'cartridge-001'
    assert new_spelling['pickable_cartridges'][0]['id'] == 'cartridge-001'
    assert new_spelling['generation'] == 2
    assert new_spelling['receipt'] != original['receipt']
