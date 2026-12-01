from collections import Counter
from dataclasses import asdict, replace
from functools import partial
from pathlib import Path

from .model import Candidate, Conflict, Missing, Request, identifier, integer
from .seat_editions.service import Catalog
from .show_aliases.service import compile_index, inspect_query
from .sightline_forecast.service import distribution, epoch_horizon, validate as signal_rules
from .matinee_cutoff.service import available, validate as validate_audience
from .session_order.service import choose_with_metrics, validate as validate_panel
from .booking_receipts.contracts import RunKey, rolling_funnel
from .booking_receipts.service import Receipts
from .subtitle_sightlines.service import assess, validate as validate_operation
from .delivery_checklist.contracts import RETAIN
from .delivery_checklist.service import build_checklist


def prepared(records, policy, base, changed):
    validate_audience(policy)
    validate_panel(policy)
    validate_operation(policy)
    signal_rules(policy)
    return compile_index(records,policy,base,changed)


def coordinates(book):
    return dict(version=book.version,epoch=book.epoch,digest=book.digest)


def _retain_evidence(hit, entry):
    if entry is None:
        return hit
    marker = {'type': 'clearance_retain', 'code': entry['code'],
              'permit': entry['permit']['name'],
              'approved_revision': entry['permit']['pinned_revision'],
              'revision': entry['revision'], 'basis': entry['basis']}
    return replace(hit, evidence=(*hit.evidence, marker))


def produce(snapshot, ask, journal, lineage=None):
    inspection, excluded = available(snapshot,ask)
    checklist = build_checklist(snapshot, ask, lineage=lineage)
    # 改版未触及放票条件时，清单裁决“沿用旧许可保留”：把该修订行并入召回集合，
    # 其余等待重审/剔除的条目仍由既有截票与运营闸门排除。
    inspection = dict(inspection)
    retained = {}
    for entry in checklist['entries']:
        if (entry['disposition'] == RETAIN and entry.get('via') == 'old_permit'
                and entry['key'] in snapshot.rows and entry['key'] not in inspection):
            inspection[entry['key']] = snapshot.rows[entry['key']]
            retained[entry['key']] = entry
    view = replace(snapshot,rows=inspection)
    results, evidence = inspect_query(view,ask)
    if retained:
        results = [_retain_evidence(hit, retained.get(hit.key)) for hit in results]
    window = epoch_horizon(view,ask.at)
    traffic = journal.observations(view.epoch,window['first_observation'],window['before'])
    lane, scorecard, descriptions = distribution(view,ask,results,traffic)
    plan, gates = assess(view,ask,scorecard,lane)
    reasons = dict(Counter(excluded)+Counter(gates))
    output = choose_with_metrics(view,ask,lane,plan)
    output['route'] = lane.lane
    output['observation_window'] = window
    output.update(digest=view.digest,search=evidence,at=ask.at,filtered=reasons,recalled=len(results),
                  signals=asdict(descriptions),experiment=lane.experiment,bucket=lane.bucket,route_reason=lane.reason,
                  checklist=checklist)
    return output


class Desk:
    def __init__(self, folder):
        self.catalog = Catalog(Path(folder,'editions.db'),prepared)
        self.receipts = Receipts(Path(folder,'receipts.db'))

    def status(self):
        state = coordinates(self.catalog.read())
        state['status'] = 'ok'
        return state

    def activity(self):
        head = self.status()
        picked = head['epoch']
        evidence = self.receipts.summary(picked)
        versions = self.catalog.release_info(head['version'])
        return {'head':head,'observations':evidence,'generation':versions,
                'history':self.catalog.history(),'recent':self.receipts.timeline(picked,0,20)}

    def find(self, instruction):
        mesh = instruction if isinstance(instruction, Request) else Request.parse(instruction)
        for _ in (0,1,2):
            view = self.catalog.read()
            receipt = RunKey.build(mesh,view)
            answer = self.receipts.replay(receipt)
            if answer is None:
                answer = produce(view,mesh,self.receipts,lineage=self.catalog.revision_row)
                if self.catalog.read().epoch != view.epoch:
                    continue
                answer = self.receipts.save(receipt,answer['route'],answer)
            if self.catalog.read().epoch == view.epoch:
                return answer
        raise Conflict('CATALOG_MOVED_DURING_REQUEST')

    def checklist(self, instruction):
        mesh = instruction if isinstance(instruction, Request) else Request.parse(instruction)
        view = self.catalog.read()
        return build_checklist(view, mesh, lineage=self.catalog.revision_row)

    def funnel(self, request):
        latest = self.catalog.read()
        timestamp = integer(request.get('at'),'report cutoff')
        active = integer(request.get('epoch',latest.epoch),'activation')
        return {'epoch':active,'at':timestamp,'windows':rolling_funnel(self.receipts,active,timestamp)}

    def citation(self, instruction):
        segment = Request.parse(instruction)
        publication = self.catalog.read()
        if integer(instruction.get('version'),'citation release',1) != publication.version:
            raise Conflict('CITATION_GENERATION_EXPIRED')
        documents, _ = available(publication,segment)
        entry = identifier(instruction.get('document'),'citation document')
        resource = documents.get(entry)
        expected = integer(instruction.get('revision'),'citation revision',1)
        if resource is None or resource['revision'] != expected:
            raise Missing('NO_CURRENT_CITATION')
        checked, _ = assess(publication,segment,[Candidate(entry,resource,1)],None)
        if not checked:
            raise Missing('NO_CURRENT_CITATION')
        article = resource['body']
        start = integer(instruction.get('start'),'start',0,len(article))
        stop = integer(instruction.get('end'),'end',start+1,len(article))
        if self.catalog.read().epoch != publication.epoch:
            raise Conflict('CATALOG_MOVED_DURING_REQUEST')
        return dict(version=publication.version,document=entry,revision=expected,quote=article[start:stop])
