-- 영상 수정본 묶음(대표 요청 2026-12-24 · 1화 수정 요청서): 지정 구간·컷만 새로 만들어 파일로 보낸다
alter table public.pipeline_tasks drop constraint if exists pipeline_tasks_kind_check;
alter table public.pipeline_tasks add constraint pipeline_tasks_kind_check
  check (kind in ('writers_room','director','prep_cut','generate','store','video_review','bgm','voice_design','voice_save','voice_cast',
                  'assemble','edit_command','photo_design','photo_set','bible_extract','photo_describe','bible_place','bible_prompt','api_check','bible_suggest','upscale',
                  'coord_review','cut_review','balance_check','narration','song_analyze','gpt_cast','auto_run','bgm_plan','bgm_make','intro_plan','sub_sync','line_fix','fix_pack'));
notify pgrst, 'reload schema';
