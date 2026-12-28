import{l as e}from"./enums-yqgrqsZf.js";import"./_config-BdCRBtAy.js";function t(e){return!!e?.file_path.endsWith(`.yaml`)}function n(e){return!!e?.file_path.startsWith(`base/`)}function r(e){return n(e)?`/api/source-base/${e.file_path.slice(5,-5)}`:`/api/source/${e.domain}`}function i(t){return{domain:t.file_path,url:``,file_path:t.file_path,language:e.english,version:t.version,md5:``,crawler_id:t.name,github_url:t.github_url,is_disabled:!1,is_local:t.is_local,has_manga:!1,has_mtl:!1,can_search:!1,can_login:!1,total_commits:0,total_novels:0,contributors:[],hosts:t.hosts}}function a(e){return{...i({name:e,file_path:`base/${e}.yaml`,version:0,hosts:[],is_local:!1,is_published:!1,github_url:``}),crawler_id:``}}var o=`# Which theme or engine this describes, and how to recognise a site that uses it.
spec: 1

novel:
  title: { css: "h1" }
  cover: { css: ".cover img", attr: [data-src, src] }
  authors: { css: ".author a", all: true }
  synopsis: { css: ".summary" }

toc:
  # The chapter list is on the novel page. Name another address if it is not.
  request:
    from:
      - page: novel
  items:
    css: ".chapter-list a"
    fields:
      title: {}
      url: { attr: href }

chapter:
  body:
    css: ".chapter-content"
`;function s(t){return{domain:t,url:`https://${t}/`,file_path:`specs/${t}.yaml`,language:e.english,version:0,md5:``,crawler_id:``,github_url:``,is_disabled:!1,is_local:!1,has_manga:!1,has_mtl:!1,can_search:!1,can_login:!1,total_commits:0,total_novels:0,contributors:[]}}function c(e){return!e.crawler_id}export{c as a,r as c,t as i,i as n,a as o,n as r,s,o as t};