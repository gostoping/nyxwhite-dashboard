-- 대사 한 문장 다시 녹음(대표 요청 2026-12-22): 말로 편집 → 영상은 그대로, 틀린 발음이 든 문장 소리만 그 컷 목소리로 다시 녹음해 바꿔 끼운다
alter table public.pipeline_tasks drop constraint if exists pipeline_tasks_kind_check;
alter table public.pipeline_tasks add constraint pipeline_tasks_kind_check
  check (kind in ('writers_room','director','prep_cut','generate','store','video_review','bgm','voice_design','voice_save','voice_cast',
                  'assemble','edit_command','photo_design','photo_set','bible_extract','photo_describe','bible_place','bible_prompt','api_check','bible_suggest','upscale',
                  'coord_review','cut_review','balance_check','narration','song_analyze','gpt_cast','auto_run','bgm_plan','bgm_make','intro_plan','sub_sync','line_fix'));
notify pgrst, 'reload schema';
