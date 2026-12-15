import { useEffect, useState } from 'react';
import { apiClient } from '../../services/api';

function assessmentName(id) {
  if (id === 'final') return 'Final assessment';
  if (id === 'legacy-final') return 'Earlier final (legacy grading)';
  return 'Lesson ' + Number(id.slice(7));
}

export default function BdTrainingReport({ showLearner = true }) {
  const [open,setOpen] = useState(false);
  const [page,setPage] = useState(1);
  const [reload,setReload] = useState(0);
  const [data,setData] = useState(null);
  const [error,setError] = useState(false);
  function refresh(update) {
    setData(null);
    setError(false);
    update();
  }
  useEffect(() => {
    if (!open) return;
    let active = true;
    apiClient('/reports/bd-desk-attempts/?page=' + page).then(result => {
      if (active) setData(result);
    }).catch(() => { if (active) setError(true); });
    return () => { active = false; };
  }, [open,page,reload]);
  return <details className="card" style={{marginBottom: 16}} onToggle={event => refresh(() => setOpen(event.currentTarget.open))}>
    <summary style={{cursor:'pointer',fontWeight:600}}>BD Training assessment results</summary>
    {open && <div style={{marginTop:12}}>
      {error ? <p role="alert">Results could not be loaded. <button type="button" onClick={()=>refresh(()=>setReload(n=>n+1))}>Retry</button></p>
        : !data ? <p role="status">Loading results…</p>
        : !data.results.length ? <p>No assessment attempts yet.</p>
        : <><div style={{overflowX:'auto'}}><table className="data-table"><thead><tr>
        {showLearner && <th scope="col">Learner</th>}<th scope="col">Module</th><th scope="col">Assessment</th><th scope="col">Score</th><th scope="col">Result</th><th scope="col">Submitted</th>
        </tr></thead><tbody>{data.results.map(row=><tr key={row.attempt_id}>
        {showLearner && <td>{row.learner_name}</td>}<td>{row.module_name}</td><td>{assessmentName(row.assessment_id)}</td>
        <td>{row.score}/{row.total}</td><td>{row.passed?'Passed':'Retry'}</td><td>{new Date(row.completed_at).toLocaleString()}</td>
        </tr>)}</tbody></table></div>
        {data.count>50 && <nav aria-label="Assessment result pages"><button type="button" disabled={page===1} onClick={()=>refresh(()=>setPage(p=>p-1))}>Previous</button> Page {page} of {Math.ceil(data.count/50)} <button type="button" disabled={page*50>=data.count} onClick={()=>refresh(()=>setPage(p=>p+1))}>Next</button></nav>}</>}
    </div>}
  </details>;
}
