-- 대본이 바뀐 씬만 다시 설계(대표 요청): 그 씬의 예전 생성은 '취소'로 돌려 보관(영상·테이크는 그대로)하고 감독이 새 확정본으로 다시 짠다
create or replace function public.nyx_redesign_scenes(p_episode uuid, p_scenes int[]) returns uuid
language plpgsql security definer set search_path = public as $$
declare v_id uuid; v_base int;
begin
  if not public.nyx_is_owner() then raise exception '대표만 할 수 있습니다'; end if;
  if coalesce(array_length(p_scenes, 1), 0) = 0 then raise exception '씬을 고르세요'; end if;
  if exists (select 1 from public.production_cuts where episode_id = p_episode and scene_no = any(p_scenes) and status in ('approved', 'generating', 'reviewing')) then
    raise exception '그 씬에 지금 만들고 있는 영상이 있습니다 — 끝난 뒤 다시 누르세요';
  end if;
  select (coalesce(max(cut_no), 0) / 100 + 1) * 100 into v_base from public.production_cuts where episode_id = p_episode and scene_no = any(p_scenes);
  update public.production_cuts set status = 'cancelled', cut_no = cut_no + v_base, updated_at = now()
   where episode_id = p_episode and scene_no = any(p_scenes) and status <> 'cancelled';
  delete from public.production_cuts c where episode_id = p_episode and scene_no = any(p_scenes) and status = 'cancelled'
     and not exists (select 1 from public.production_takes t where t.cut_id = c.id);
  insert into public.pipeline_tasks (kind, episode_id, payload)
  values ('director', p_episode, jsonb_build_object('scenes', to_jsonb(p_scenes), 'note', '대본이 바뀐 씬 다시 설계')) returning id into v_id;
  perform public.nyx_log('대표', '바뀐 씬 다시 설계: S#' || array_to_string(p_scenes, ', S#'), p_episode, null);
  return v_id;
end $$;
revoke all on function public.nyx_redesign_scenes(uuid, int[]) from public, anon;
grant execute on function public.nyx_redesign_scenes(uuid, int[]) to authenticated;
