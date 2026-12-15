-- 소개자막(12/15): 인물 첫 등장 '태강그룹 회장 / 박서아', 시점 '3년 전' — 대사 자막과 따로 화면에 새기는 글자
alter table public.bible_entries add column if not exists intro_caption text;
comment on column public.bible_entries.intro_caption is '소개자막 문구(인물 첫 등장 때 이름 위에 나오는 소속·직함). 비우면 감독이 대본에서 찾음';

create or replace function public.agent_intro_chars(p_token text, p_series uuid) returns jsonb
language plpgsql stable security definer set search_path = public as $$
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  return (select coalesce(jsonb_agg(jsonb_build_object('name', be.name, 'summary', be.summary, 'intro', be.intro_caption,
            'same_as', (select o.name from public.bible_entries o where o.id = be.same_as)) order by be.sort_order, be.created_at), '[]')
          from public.bible_entries be where be.series_id = p_series and be.category = 'character');
end $$;
revoke all on function public.agent_intro_chars(text, uuid) from public;
grant execute on function public.agent_intro_chars(text, uuid) to anon, authenticated;

alter table public.pipeline_tasks drop constraint if exists pipeline_tasks_kind_check;
alter table public.pipeline_tasks add constraint pipeline_tasks_kind_check
  check (kind in ('writers_room','director','prep_cut','generate','store','video_review','bgm','voice_design','voice_save','voice_cast',
                  'assemble','edit_command','photo_design','photo_set','bible_extract','photo_describe','bible_place','bible_prompt','api_check','bible_suggest','upscale',
                  'coord_review','cut_review','balance_check','narration','song_analyze','gpt_cast','auto_run','bgm_plan','bgm_make','intro_plan'));
notify pgrst, 'reload schema';
