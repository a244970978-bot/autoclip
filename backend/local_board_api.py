"""Same-origin local routes; mounted only behind the caption app's loopback boundary."""
from fastapi import File, Form, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from backend.services.local_board import Board


class Visibility(BaseModel):
    model_config=ConfigDict(extra='forbid')
    hidden:bool=Field(strict=True)


class StopItem(BaseModel):
    model_config=ConfigDict(extra='forbid')
    job_id:str|None=Field(default=None,pattern=r'^[a-f0-9]{32}$')


def install_board(app,workspace):
    board=Board(workspace)

    @app.get('/api/board/projects')
    def projects():return board.projects()

    @app.post('/api/board/import')
    def add(video:UploadFile=File(...),token:str=Form(...,min_length=32,max_length=32),brief:str=Form('',max_length=240)):
        try:return board.ingest(video.file,video.filename or '',token,brief)
        finally:video.file.close()

    @app.get('/api/board/projects/{pid}/cards')
    def cards(pid:str):return board.cards(pid)

    @app.post('/api/board/projects/{pid}/cancel')
    def cancel(pid:str,body:StopItem):return board.cancel(pid,body.job_id)

    @app.post('/api/board/projects/{pid}/jobs/{jid}/cards/{cid}/visibility')
    def visibility(pid:str,jid:str,cid:str,body:Visibility):return board.visibility(pid,jid,cid,body.hidden)

    return board
