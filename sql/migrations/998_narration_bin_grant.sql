-- 997의 내레이션 보관함 표에 대시보드(로그인한 사용자) 권한 부여(정책은 997에 있음)
grant select, insert, update, delete on public.narration_clips to authenticated;
