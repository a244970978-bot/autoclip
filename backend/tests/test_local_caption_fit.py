from backend.services.local_captions import caption_track
from backend.services.studio.caption_layout import width

def test_long_chinese_caption_wraps_without_deleting_text_and_uses_smaller_shared_type():
    text='这是一个专门测试字幕是否能够在播放器缩小时自动换行并且保留完整意思的合成句子。'
    draft=dict(id='captions',title='test',aspect='original',subtitles=True,subtitle_style='clean',
               scenes=[dict(id='a',start=0,end=12)])
    cue=dict(id='c00001',start=0,end=12,text=text)
    track=caption_track([cue],draft,dict(width=1920,height=1080))
    style=track['typography']
    assert .03<style['font_fraction']<.045
    pages=[r['text'] for r in track['output']]
    assert len(pages)>1 and any('\n' in p for p in pages)
    assert ''.join(p.replace('\n','') for p in pages)==text
    assert all(len(p.splitlines())<=2 and all(width(line)<=18 for line in p.splitlines()) for p in pages)
    assert track['duration']==12
    portrait=caption_track([cue],dict(draft,aspect='portrait'),dict(width=1920,height=1080))
    assert portrait['typography']['line_limit']<=14
    assert portrait['typography']['font_fraction']<style['font_fraction']

def test_local_burn_uses_explicit_type_but_legacy_burn_style_does_not_change(tmp_path):
    from backend.services.publish_export import _build_filter,ExportRequest
    srt=tmp_path/'captions.srt';srt.write_text('1\n00:00:00,000 --> 00:00:01,000\nexample\n')
    req=ExportRequest('a','b',layout='none');spec=dict(layout='none',w=1920,h=1080)
    assert 'Fontsize=16' in _build_filter(req,spec,srt,None,None)[0]
    filtered=_build_filter(req,spec,srt,None,None,subtitle_style_override='Fontsize=10.4,MarginV=28')
    assert 'Fontsize=10.4,MarginV=28' in filtered[0]
