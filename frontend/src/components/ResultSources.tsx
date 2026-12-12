import type { ResultSource } from "../lib/resultBlocks";
import { safeExternalUrl } from "../lib/resultBlocks";
import { useKnowledgeCitation, useKnowledgeSourceAllow } from "./KnowledgeCitationProvider";
import { knowledgeReferenceKey } from "../lib/knowledgeCitation";
import { ResultAsset } from "./ResultAsset";

export function ResultSources({ items }: { items: ResultSource[] }) {
  const citation = useKnowledgeCitation();
  const allowed = useKnowledgeSourceAllow();
  return <div className="result-sources"><p className="result-muted">来源（回答提供）</p>{items.map((source) => {
    const key = source.url && knowledgeReferenceKey(source.url, window.location.origin);
    const internal = key && allowed?.has(key);
    const url = key ? undefined : safeExternalUrl(source.url);
    return <details className="result-details" key={source.id}>
      <summary><span>[{source.id}] {source.title}</span></summary>
      {url ? <p><a href={url} target="_blank" rel="noreferrer noopener">{url}</a></p> : null}
      {internal && <p><button type="button" onClick={() => citation?.openFromHref(source.url!, allowed)}>查看知识库来源</button></p>}
      {source.locator ? <p>{source.locator}</p> : null}
      {source.quote ? <blockquote>{source.quote}</blockquote> : null}
      {source.ref ? <ResultAsset asset={source.ref} /> : null}
      {!url && !internal && !source.ref ? <p className="result-muted">未提供可打开的来源链接。</p> : null}
    </details>;
  })}</div>;
}
