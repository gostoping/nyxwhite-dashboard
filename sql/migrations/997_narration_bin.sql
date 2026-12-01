-- 내레이션 보관함 (대표 결정 2026-12-01)
-- 내레이션·화면 밖 목소리는 후반 작업: 편집 탭에서 "대사·감정·누구 목소리"만 넣고 만들기 → 보관함에 길이와 함께 쌓이고
-- 대표가 끌어서 타임라인의 내레이션 줄에 놓는다. 장면 준비 단계에서는 더 이상 내레이션 목소리를 만들지 않는다.

create table if not exists public.narration_clips (
  id          uuid primary key default gen_random_uuid(),
  episode_id  uuid not null references public.episodes(id) on delete cascade,
  speaker     text not null,
  text        text not null,
  emotion     text,                 -- 대표가 적은 감정(한글)
  tags        text,                 -- ElevenLabs 감정 태그(에이전트가 감정을 바꿔 넣음)
  voice       text,                 -- 실제로 쓴 목소리 이름
  voice_temp  boolean not null default false,   -- 바이블에 목소리가 없어 임시 목소리로 만들었는가
  path        text,                 -- takes 저장소의 mp3
  seconds     numeric,
  status      text not null default 'queued' check (status in ('queued','making','done','failed')),
  error       text,
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now()
);
create index if not exists narration_clips_ep on public.narration_clips(episode_id, created_at);
alter table public.narration_clips enable row level security;
drop policy if exists nyx_read on public.narration_clips;
drop policy if exists nyx_owner on public.narration_clips;
create policy nyx_read on public.narration_clips for select to authenticated using (public.nyx_is_member());
create policy nyx_owner on public.narration_clips for all to authenticated using (public.nyx_is_owner()) with check (public.nyx_is_owner());

alter table public.pipeline_tasks drop constraint if exists pipeline_tasks_kind_check;
alter table public.pipeline_tasks add constraint pipeline_tasks_kind_check
  check (kind in ('writers_room','director','prep_cut','generate','store','video_review','bgm','voice_design','voice_save','voice_cast',
                  'assemble','edit_command','photo_design','photo_set','bible_extract','photo_describe','bible_place','bible_prompt','api_check','bible_suggest','upscale',
                  'coord_review','cut_review','balance_check','narration'));

-- 에이전트가 만든 결과를 적는다
create or replace function public.agent_narration_set(p_token text, p_id uuid, p jsonb) returns void
language plpgsql security definer set search_path = public as $$
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  update public.narration_clips set
    status     = coalesce(p->>'status', status),
    tags       = coalesce(p->>'tags', tags),
    voice      = coalesce(p->>'voice', voice),
    voice_temp = coalesce((p->>'voice_temp')::boolean, voice_temp),
    path       = coalesce(p->>'path', path),
    seconds    = coalesce((p->>'seconds')::numeric, seconds),
    error      = case when p ? 'error' then p->>'error' else error end,
    updated_at = now()
  where id = p_id;
end $$;
revoke all on function public.agent_narration_set(text, uuid, jsonb) from public;
grant execute on function public.agent_narration_set(text, uuid, jsonb) to anon, authenticated;
