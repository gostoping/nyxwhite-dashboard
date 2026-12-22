-- 자막 말에 맞추기(대표 요청 2026-12-22): 편집 탭 버튼 → 에이전트가 소리를 받아써서 자막 시각을 맞추고 한 줄씩 나눈다
alter table public.pipeline_tasks drop constraint if exists pipeline_tasks_kind_check;
alter table public.pipeline_tasks add constraint pipeline_tasks_kind_check
  check (kind in ('writers_room','director','prep_cut','generate','store','video_review','bgm','voice_design','voice_save','voice_cast',
                  'assemble','edit_command','photo_design','photo_set','bible_extract','photo_describe','bible_place','bible_prompt','api_check','bible_suggest','upscale',
                  'coord_review','cut_review','balance_check','narration','song_analyze','gpt_cast','auto_run','bgm_plan','bgm_make','intro_plan','sub_sync'));
notify pgrst, 'reload schema';
