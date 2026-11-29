"""Continue only the current failed exact field; accept no report, text or times from a client."""
from backend.services.editorial_openings import valid_opening
from backend.services.editorial_preselection import POLICY, _binding, _stamp
from backend.services.editorial_read_cache import _dir, _json, _bound_task, _matches, _ID
from backend.services.local_captions import CaptionError, CaptionWorkspace


def failed_field(project, data, jid):
    try:
        current = next(j for j in reversed(data['jobs']) if j['kind'] == 'analyze' and j['status'] == 'completed')
        pid = data['id']
        if (not _matches(jid,_ID) or not _matches(pid,_ID) or project.name != pid or project.parent.name != 'projects'
                or current['id'] != jid or current['subtitle_sha256'] != data['subtitle_sha256']
                or current['hearing_policy'] != POLICY or current['one_click'] is not True):
            raise ValueError
        with (_dir(project.parent.parent) as root, _dir('projects',root) as projects,
              _dir(pid,projects) as parent, _dir('metadata',parent) as meta, _dir('job-'+jid,meta) as folder):
            task, report, result = [_json(folder,k+'.json') for k in ('task','chapters','result')]
        scope=(0,data['info']['duration']); req=current['editing_request']
        if (not _bound_task(task,pid,jid,data['source_sha256'],data['subtitle_sha256'],scope)
                or result['status']!='completed' or task['job']['editing_request']!=req
                or task['job']['hearing_policy']!=POLICY or task['project']['revision']!=data['revision']
                or task['project']['cues']!=data['cues'] or report['editing_request']!=req
                or report['hearing_policy']!=POLICY or report['scope']!=list(scope)
                or report['reading']['reused'] is not False or report['hearing_summary']['qualified']!=0
                or report['analysis_version']!='editorial_v2' or report['polish_version']!='polish_2'
                or not 1<=len(report['chapters'])<=(30 if report.get('acoustic_passage_review') else 24)):
            raise ValueError
        cleaned=[]; ids=set(); checked=0
        for c in report['chapters']:
            cid=c['id']
            if not isinstance(cid,str) or cid in ids:raise ValueError
            ids.add(cid)
            if 'preselection_review' in c:
                v=c['preselection_review']
                if (v['seal']!=_stamp(v) or v['passed'] is not False or not valid_opening(c,req)
                        or any(v[k]!=x for k,x in _binding(data,c,req).items())
                        or CaptionWorkspace._preview_draft(data,report,c) is None):raise ValueError
                checked+=1
            cleaned.append({k:v for k,v in c.items() if k!='preselection_review'})
        if checked!=report['hearing_summary']['attempted'] or not checked:raise ValueError
        fresh={k:v for k,v in report.items() if k not in ('primary_pick','final_review','hearing_summary','previewable','recommended','source_acoustic_review')}
        return dict(fresh,chapters=cleaned,reheard_from=jid,recommended=None)
    except (KeyError,ValueError,TypeError,IndexError,AttributeError,StopIteration,OSError,RecursionError) as error:
        raise CaptionError('revision_conflict') from error
