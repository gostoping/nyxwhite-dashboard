-- 노래(대표 결정 12/1): Suno 등에서 뽑은 완성곡을 화에 통째로 올리면, 에이전트가 가사 줄별 시각을 받아 적고,
-- 감독이 노래하는 쇼트마다 곡의 구간(from~to초)을 잘라 배정한다. 생성 때 그 구간 소리를 Seedance 참고 소리로 넣어 입 모양을 맞추고,
-- 편집에서는 원곡을 그 자리에 깔아 노래가 끊기지 않게 한다.
create table if not exists public.songs (
  id          uuid primary key default gen_random_uuid(),
  series_id   uuid references public.series(id) on delete cascade,
  episode_id  uuid not null references public.episodes(id) on delete cascade,
  title       text not null,
  path        text not null,          -- takes 저장소: 완성곡
  vocal_path  text,                   -- takes 저장소: 보컬만(있으면 입 모양 맞추기에 씀)
  lyrics      text,                   -- 대표가 붙여 넣은 가사(있으면 받아쓰기보다 우선)
  seconds     numeric,
  lines       jsonb not null default '[]',   -- [{"s":12.3,"e":15.8,"text":"..."}]
  status      text not null default 'queued' check (status in ('queued','analyzing','ready','failed')),
  error       text,
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now()
);
create index if not exists songs_ep on public.songs(episode_id, created_at);
alter table public.songs enable row level security;
drop policy if exists nyx_read on public.songs;
drop policy if exists nyx_owner on public.songs;
create policy nyx_read on public.songs for select to authenticated using (public.nyx_is_member());
create policy nyx_owner on public.songs for all to authenticated using (public.nyx_is_owner()) with check (public.nyx_is_owner());
grant select, insert, update, delete on public.songs to authenticated;

alter table public.pipeline_tasks drop constraint if exists pipeline_tasks_kind_check;
alter table public.pipeline_tasks add constraint pipeline_tasks_kind_check
  check (kind in ('writers_room','director','prep_cut','generate','store','video_review','bgm','voice_design','voice_save','voice_cast',
                  'assemble','edit_command','photo_design','photo_set','bible_extract','photo_describe','bible_place','bible_prompt','api_check','bible_suggest','upscale',
                  'coord_review','cut_review','balance_check','narration','song_analyze'));

create or replace function public.agent_song_set(p_token text, p_id uuid, p jsonb) returns void
language plpgsql security definer set search_path = public as $$
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  update public.songs set
    status  = coalesce(p->>'status', status),
    seconds = coalesce((p->>'seconds')::numeric, seconds),
    lines   = coalesce(p->'lines', lines),
    error   = case when p ? 'error' then p->>'error' else error end,
    updated_at = now()
  where id = p_id;
end $$;
revoke all on function public.agent_song_set(text, uuid, jsonb) from public;
grant execute on function public.agent_song_set(text, uuid, jsonb) to anon, authenticated;

create or replace function public.agent_songs_of(p_token text, p_episode uuid) returns jsonb
language plpgsql security definer set search_path = public as $$
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  return coalesce((select jsonb_agg(jsonb_build_object('id', id, 'title', title, 'path', path, 'vocal_path', vocal_path, 'seconds', seconds,
                                                       'lines', lines, 'status', status) order by created_at)
                   from public.songs where episode_id = p_episode), '[]'::jsonb);
end $$;
revoke all on function public.agent_songs_of(text, uuid) from public;
grant execute on function public.agent_songs_of(text, uuid) to anon, authenticated;
