// Runs a page's own search script against mini_dom.js and checks that it ignores accents.
//
//   node accent_search_check.js page.html picker|routes
//
// Used by apps/ttt_planner/test_route_search.py, which renders a planner ("picker", the shared
// searchable dropdown) or the /routes/ page ("routes") with the routes Sacre Bleu, Sacré Trois!
// and Tempus Fugit, and for /routes/ the segments Église Sprint and Fuego Flats. Prints one line
// per check and exits 1 if any failed.
'use strict';
const fs = require('fs');
const {loadPage, checker, Event} = require('./mini_dom');

const {check, finish} = checker();
const page = loadPage(fs.readFileSync(process.argv[2], 'utf8'));
const doc = page.document;
const visible = rows => rows.filter(row => row.style.display !== 'none');
page.run('function foldForSearch');

if (process.argv[3] === 'picker') {
    page.run('select.filter-select');
    const select = doc.querySelector('select[name="route"]');
    const input = select.parentNode.querySelector('input');
    const list = select.parentNode.querySelector('div');
    const type = text => {
        input.value = text;
        input.dispatchEvent(new Event('input'));
        return visible(list.children).map(row => row.textContent.split(' — ')[0]);
    };
    check('plain letters find the accented route', type('sacre trois'), ['Sacré Trois!']);
    check('and the plain one beside it', type('SACRE'), ['Sacre Bleu', 'Sacré Trois!']);
    check('an accent typed still matches', type('sacré t'), ['Sacré Trois!']);
    check('a route without accents is found as before', type('tempus'), ['Tempus Fugit']);
    check('nothing matching says so', type('zzz'), ['No matches']);

    type('sacre trois');
    visible(list.children)[0].dispatchEvent(new Event('mousedown', {bubbles: true}));
    check('picking it chooses that route', select.options[select.selectedIndex].textContent.split(' — ')[0], 'Sacré Trois!');
    check('and shows its name with the accent', input.value.split(' — ')[0], 'Sacré Trois!');
} else {
    page.run('function filterRoutes');
    const routes = text => {
        filterRoutes(text);
        return visible(doc.querySelectorAll('#routes-table .route-row')).map(row => row.querySelector('a').textContent);
    };
    check('plain letters find the accented route', routes('sacre trois'), ['Sacré Trois!']);
    check('an accent typed still matches', routes('Sacré T'), ['Sacré Trois!']);
    check('a world still matches', routes('watopia'), ['Tempus Fugit']);
    check('an empty search shows every route', routes('  ').length, 3);

    const segments = text => {
        doc.getElementById('seg-search').value = text;
        segApplyFilters();
        return visible(doc.querySelectorAll('#segments-table tbody tr[data-seg-type]')).map(row => row.querySelector('a').textContent);
    };
    check('plain letters find the accented segment', segments('eglise'), ['Église Sprint']);
    check('an empty search shows every segment', segments('').length, 2);
}
finish();
