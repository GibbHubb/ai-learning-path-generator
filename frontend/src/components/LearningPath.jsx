import React, { useEffect, useState } from 'react';
import axios from 'axios';
import { downloadMarkdown, downloadIcs } from '../utils/exportMarkdown';
import MilestoneNotes from './MilestoneNotes';
import MilestoneTasks from './MilestoneTasks';
import QuizModal from './QuizModal';
import LiveAlert from './LiveAlert';
import { isHttpUrl } from '../utils/safeUrl';
import './LearningPath.css';

// AP31 — relative by default, so the SPA and the API share an origin in
// production and there is no build-time URL to get wrong. Local dev is
// unchanged: vite.config.js already proxies /api to localhost:8000.
const API_BASE = import.meta.env.VITE_API_BASE || '/api';

function parseResource(r) {
    try {
        const obj = typeof r === 'string' ? JSON.parse(r) : r;
        if (obj && obj.url) return obj; // {title, url, type}
    } catch { /* not JSON — plain string */ }
    return null;
}

const TYPE_ICON = { video: '🎬', docs: '📖', article: '📰' };

// AP50 — the server asks each suggested link's site whether the page exists
// (backend/link_check.py) and stores the answer on the resource. Shown as text
// plus an icon, never colour alone. A resource stored before AP50 has no
// status and reads as "Not checked".
const LINK_STATUS = {
    verified: { icon: '✓', label: 'Link checked', hint: 'The site answered when this link was checked.' },
    unverified: { icon: '?', label: 'Unconfirmed', hint: 'The site did not confirm this page (it may block automated checks). Check it before relying on it.' },
    dead: { icon: '✕', label: 'Broken link', hint: 'The site said this page does not exist, or the site could not be reached.' },
    unchecked: { icon: '–', label: 'Not checked', hint: 'This link was suggested before links were checked.' },
};

function linkStatusOf(obj) {
    return LINK_STATUS[obj.link_status] ? obj.link_status : 'unchecked';
}

function hasCheckedLinks(m) {
    return (m.resources || []).some((r) => {
        const obj = parseResource(r);
        return obj && obj.link_status;
    });
}

// True while some milestone still shows the generator's plain-string resources,
// i.e. its background enrichment + link check has not landed yet. A milestone
// with no resources at all has nothing to wait for.
function awaitingLinkChecks(milestones) {
    return milestones.some((m) => (m.resources || []).length > 0 && !hasCheckedLinks(m));
}

// Enrichment runs milestone by milestone after the response (a model call plus up
// to 4 s of link checks each), so an 8-milestone path can take a minute or more.
const LINK_POLL_MS = 3000;
const LINK_POLL_MAX = 60; // three minutes, then stop: a failed enrichment never lands

function checkedOn(obj) {
    if (!obj.checked_at) return '';
    const d = new Date(obj.checked_at);
    return Number.isNaN(d.getTime()) ? '' : ` Checked ${d.toLocaleDateString()}.`;
}

const LearningPath = ({ pathData, onBack, onRefresh, user, onSignIn }) => {
    const [milestones, setMilestones] = useState(pathData.milestones || []);
    const [expandedMilestone, setExpandedMilestone] = useState(null);
    const [totalXp, setTotalXp] = useState(pathData.total_xp || 0);
    const [streakDays, setStreakDays] = useState(pathData.streak_days || 0);
    const [copied, setCopied] = useState(false);
    const [isPublic, setIsPublic] = useState(pathData.is_public || false);
    // AP5 — which milestone id is currently showing its feedback panel
    const [feedbackPromptId, setFeedbackPromptId] = useState(null);
    const [feedbackSubmitting, setFeedbackSubmitting] = useState(false);
    const [pathAdjustedFlash, setPathAdjustedFlash] = useState(false);
    // AP8 — when set, the QuizModal renders for this milestone id
    const [quizForMilestoneId, setQuizForMilestoneId] = useState(null);
    // AP24 — version history
    const [currentVersion, setCurrentVersion] = useState(pathData.current_version || null);
    const [revisionsOpen, setRevisionsOpen] = useState(false);
    const [revisions, setRevisions] = useState([]);
    const [revisionsLoaded, setRevisionsLoaded] = useState(false);
    const [restoring, setRestoring] = useState(false);
    // AP40 — these actions used to fail into console.warn only: invisible to every
    // user, sighted or not. One announced message for whichever failed last.
    const [actionError, setActionError] = useState('');
    // AP50 — resources are enriched and link-checked in the background after a
    // path is generated, so a fresh path first shows the generator's plain titles.
    // Re-read it every few seconds until every milestone carries checked links
    // (or a minute passes), so the labels appear without a reload.
    useEffect(() => {
        if (!pathData.just_generated || !awaitingLinkChecks(pathData.milestones || [])) return undefined;
        let cancelled = false;
        let tries = 0;
        let timer;
        const tick = async () => {
            tries += 1;
            try {
                const res = await axios.get(`${API_BASE}/paths/${pathData.id}`, { withCredentials: true });
                if (cancelled) return;
                const fresh = res.data.milestones || [];
                // Upgrade only: take a milestone's resources once they carry checked
                // links, and never let a slower, older response replace them (or
                // anything a restore / difficulty change put there meanwhile).
                setMilestones((prev) => prev.map((m) => {
                    const f = fresh.find((x) => x.id === m.id);
                    return f && hasCheckedLinks(f) && !hasCheckedLinks(m) ? { ...m, resources: f.resources } : m;
                }));
                if (!awaitingLinkChecks(fresh)) return;
            } catch { /* keep what is on screen; try again */ }
            if (!cancelled && tries < LINK_POLL_MAX) timer = setTimeout(tick, LINK_POLL_MS);
        };
        timer = setTimeout(tick, LINK_POLL_MS);
        return () => { cancelled = true; clearTimeout(timer); };
    }, [pathData.id]); // eslint-disable-line react-hooks/exhaustive-deps

    const failed = (what, err) => {
        console.warn(what, err);
        setActionError(`${what}. Please try again.`);
    };

    const openRevisions = async () => {
        const nowOpen = !revisionsOpen;
        setRevisionsOpen(nowOpen);
        if (nowOpen && !revisionsLoaded) {
            try {
                const res = await axios.get(`${API_BASE}/paths/${pathData.id}/revisions`, { withCredentials: true });
                setRevisions(res.data || []);
                setRevisionsLoaded(true);
            } catch (err) {
                failed('Could not load the version history', err);
            }
        }
    };

    const restoreRevision = async (revisionNumber) => {
        if (restoring) return;
        setRestoring(true);
        setActionError('');
        try {
            const res = await axios.post(
                `${API_BASE}/paths/${pathData.id}/revisions/${revisionNumber}/restore`,
                {},
                { withCredentials: true },
            );
            const p = res.data;
            setMilestones(p.milestones || []);
            setTotalXp(p.total_xp || 0);
            setStreakDays(p.streak_days || 0);
            setCurrentVersion(p.current_version || null);
            // Refresh the revisions list (now includes the new 'restore' row).
            setRevisionsLoaded(false);
            setRevisions([]);
        } catch (err) {
            failed('Could not restore that version', err);
        } finally {
            setRestoring(false);
        }
    };

    // AP8 — local-state patch when a quiz attempt passes (called from QuizModal).
    // The server has already marked the milestone complete + recomputed XP/streak.
    const handleQuizPassed = (result) => {
        if (!quizForMilestoneId) return;
        setMilestones((prev) => prev.map((m) =>
            m.id === quizForMilestoneId ? { ...m, completed: true } : m
        ));
        if (typeof result.total_xp === 'number') setTotalXp(result.total_xp);
        if (typeof result.streak_days === 'number') setStreakDays(result.streak_days);
        // AP5 — surface the feedback prompt the same way toggleComplete does
        setFeedbackPromptId(quizForMilestoneId);
    };

    const toggleMilestone = (milestoneId) => {
        setExpandedMilestone(expandedMilestone === milestoneId ? null : milestoneId);
    };

    const toggleComplete = async (milestone) => {
        setActionError('');
        try {
            const wasCompleted = milestone.completed;
            const res = await axios.patch(`${API_BASE}/milestones/${milestone.id}`, {
                completed: !wasCompleted
            });

            setMilestones(milestones.map(m =>
                m.id === milestone.id
                    ? { ...m, completed: !m.completed }
                    : m
            ));

            // AP4 — update XP + streak from response
            if (res.data.total_xp !== undefined) setTotalXp(res.data.total_xp);
            if (res.data.streak_days !== undefined) setStreakDays(res.data.streak_days);

            // AP5 — if the milestone was just marked complete (not unchecked), ask for feedback
            if (!wasCompleted) {
                setFeedbackPromptId(milestone.id);
            } else {
                setFeedbackPromptId((current) => (current === milestone.id ? null : current));
            }
        } catch (error) {
            failed('Could not update that milestone', error);
        }
    };

    // AP5 — submit difficulty feedback, optionally replace remaining milestones
    const submitFeedback = async (milestone, feedback) => {
        if (feedbackSubmitting) return;
        setFeedbackSubmitting(true);
        setActionError('');
        try {
            const res = await axios.post(
                `${API_BASE}/milestones/${milestone.id}/feedback`,
                { milestone_id: milestone.id, feedback }
            );

            if (feedback === 'too_easy' || feedback === 'too_hard') {
                if (res.data && Array.isArray(res.data.milestones)) {
                    setMilestones(res.data.milestones);
                    setPathAdjustedFlash(true);
                    setTimeout(() => setPathAdjustedFlash(false), 2500);
                }
            }
            setFeedbackPromptId(null);
        } catch (err) {
            failed('Could not send your feedback', err);
        } finally {
            setFeedbackSubmitting(false);
        }
    };

    const handleShare = async () => {
        setActionError('');
        try {
            if (!isPublic) {
                await axios.patch(`${API_BASE}/paths/${pathData.id}/share`, { is_public: true });
                setIsPublic(true);
            }
            const url = `${window.location.origin}/share/${pathData.id}`;
            await navigator.clipboard.writeText(url);
            setCopied(true);
            setTimeout(() => setCopied(false), 2000);
        } catch (err) {
            failed('Could not share this path', err);
        }
    };

    const handleExport = () => {
        downloadMarkdown({ ...pathData, milestones });
    };

    const completedCount = milestones.filter(m => m.completed).length;
    const totalCount = milestones.length;
    const progressPercentage = totalCount ? (completedCount / totalCount) * 100 : 0;
    const totalHours = milestones.reduce((sum, m) => sum + m.estimated_hours, 0);

    return (
        <div className="learning-path-container">
            {/* AP8 — quiz modal portal */}
            {quizForMilestoneId && (
                <QuizModal
                    milestoneId={quizForMilestoneId}
                    onClose={() => setQuizForMilestoneId(null)}
                    onPassed={handleQuizPassed}
                    returnFocusId={`milestone-toggle-${quizForMilestoneId}`}
                />
            )}
            {/* AP40 — role=status so the adjustment is announced, not only flashed */}
            <div role="status" className={pathAdjustedFlash ? 'path-adjusted-flash glass-card fade-in' : undefined}>
                {pathAdjustedFlash ? '✨ Path adjusted!' : ''}
            </div>
            <div className="path-header glass-card fade-in">
                <button className="btn btn-secondary back-button" onClick={onBack}>
                    ← Back
                </button>

                <div className="path-header-content">
                    <h1 className="path-title">{pathData.title}</h1>
                    {currentVersion && (
                        <div style={{ fontSize: '0.8rem', color: '#94a3b8', marginBottom: '0.25rem' }}>
                            🕰 {currentVersion}
                        </div>
                    )}
                    <p className="path-description">{pathData.description}</p>

                    <div className="path-meta">
                        <span className="badge badge-primary">{pathData.experience_level}</span>
                        <span className="meta-item">⏱️ {pathData.time_commitment}</span>
                        <span className="meta-item">📚 {totalHours} total hours</span>
                        <span className="meta-item">
                            ✅ {completedCount}/{totalCount} completed
                        </span>
                        {/* AP4 — XP + streak badges */}
                        <span className="xp-badge">⭐ {totalXp} XP</span>
                        {streakDays > 0 && (
                            <span className="streak-badge">🔥 {streakDays} day streak</span>
                        )}
                    </div>

                    <div className="progress-section">
                        <div
                            className="progress-bar"
                            role="progressbar"
                            aria-label="Path progress"
                            aria-valuemin={0}
                            aria-valuemax={100}
                            aria-valuenow={Math.round(progressPercentage)}
                        >
                            <div
                                className="progress-fill"
                                style={{ width: `${progressPercentage}%` }}
                            ></div>
                        </div>
                        <span className="progress-text">{Math.round(progressPercentage)}% Complete</span>
                    </div>

                    <LiveAlert message={actionError} style={{ marginTop: '0.75rem' }} />

                    {/* AP2 — Share + Export buttons */}
                    <div className="path-actions">
                        <button className="btn btn-share" onClick={handleShare}>
                            {copied ? '✓ Link copied!' : '🔗 Share'}
                        </button>
                        <button className="btn btn-export" onClick={handleExport}>
                            📥 Export .md
                        </button>
                        {/* AP25 — calendar export (AP29: reminders always included) */}
                        <button
                            className="btn btn-secondary"
                            onClick={async () => {
                                setActionError('');
                                try { await downloadIcs(API_BASE, pathData.id); }
                                catch (err) { failed('Calendar export failed', err); }
                            }}
                            title="Download an .ics calendar file with milestone reminders"
                        >
                            📅 Add to calendar
                        </button>
                        {/* AP29 — same calendar plus a recurring weekly study block */}
                        <button
                            className="btn btn-secondary"
                            onClick={async () => {
                                setActionError('');
                                try { await downloadIcs(API_BASE, pathData.id, { studyBlocks: true }); }
                                catch (err) { failed('Calendar export failed', err); }
                            }}
                            title="Download the calendar with a recurring weekly study block"
                        >
                            📅 + study blocks
                        </button>
                        {/* AP24 — version history (owner only) */}
                        {user && (
                            <button className="btn btn-secondary" onClick={openRevisions} aria-expanded={revisionsOpen}>
                                🕰 Versions
                            </button>
                        )}
                    </div>

                    {/* AP24 — revisions panel */}
                    {revisionsOpen && user && (
                        <div style={{ marginTop: '0.75rem', padding: '0.75rem', background: 'rgba(30, 41, 59, 0.5)', borderRadius: '0.5rem' }}>
                            <div style={{ fontSize: '0.85rem', color: '#cbd5e1', fontWeight: 600, marginBottom: '0.5rem' }}>
                                Version history (newest first)
                            </div>
                            {revisions.length === 0 && (
                                <div role="status" style={{ fontSize: '0.8rem', color: '#94a3b8' }}>
                                    {revisionsLoaded ? 'No revisions yet.' : 'Loading…'}
                                </div>
                            )}
                            {[...revisions].reverse().map((r) => (
                                <div key={r.revision_number} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '0.3rem 0' }}>
                                    <span style={{ fontSize: '0.85rem', color: '#e2e8f0' }}>
                                        v{r.revision_number} · {r.trigger}
                                        <span style={{ color: '#94a3b8', marginLeft: '0.4rem' }}>
                                            {new Date(r.created_at).toLocaleString()}
                                        </span>
                                    </span>
                                    <button
                                        className="btn btn-ghost"
                                        onClick={() => restoreRevision(r.revision_number)}
                                        disabled={restoring}
                                        style={{ fontSize: '0.8rem', padding: '0.3rem 0.6rem' }}
                                        title="Replace current milestones with this snapshot (itself versioned)"
                                    >
                                        Restore
                                    </button>
                                </div>
                            ))}
                        </div>
                    )}
                </div>
            </div>

            <div className="milestones-container">
                <h2 className="milestones-title fade-in">Your Learning Journey</h2>

                <div className="milestones-timeline">
                    {milestones.map((milestone, index) => (
                        <div
                            key={milestone.id}
                            className={`milestone-card glass-card fade-in ${milestone.completed ? 'completed' : ''}`}
                            style={{ animationDelay: `${index * 0.1}s` }}
                        >
                            {/* AP40 — the header used to be a <div onClick>: unreachable by
                                keyboard. The title is now the disclosure button. */}
                            <div className="milestone-header">
                                <div className="milestone-number" aria-hidden="true">
                                    {milestone.completed ? '✓' : index + 1}
                                </div>

                                <div className="milestone-info">
                                    <h3 className="milestone-title">
                                        <button
                                            type="button"
                                            className="milestone-toggle"
                                            id={`milestone-toggle-${milestone.id}`}
                                            aria-expanded={expandedMilestone === milestone.id}
                                            aria-controls={`milestone-details-${milestone.id}`}
                                            onClick={() => toggleMilestone(milestone.id)}
                                        >
                                            <span className="sr-only">Milestone {index + 1}: </span>
                                            {milestone.title}
                                        </button>
                                    </h3>
                                    <div className="milestone-meta">
                                        <span className="milestone-hours">⏱️ {milestone.estimated_hours}h</span>
                                        {milestone.completed && (
                                            <span className="badge badge-success">Completed</span>
                                        )}
                                    </div>
                                </div>

                                <div className="milestone-actions">
                                    <button
                                        type="button"
                                        className="checkbox-button"
                                        aria-pressed={!!milestone.completed}
                                        aria-label={`Mark "${milestone.title}" complete`}
                                        onClick={() => toggleComplete(milestone)}
                                    >
                                        <span className={`checkbox ${milestone.completed ? 'checked' : ''}`} aria-hidden="true">
                                            {milestone.completed && '✓'}
                                        </span>
                                    </button>

                                    {/* Pointer convenience only: the title button above is the
                                        keyboard/AT control, so this one stays out of the tab order. */}
                                    <button
                                        type="button"
                                        className="expand-button"
                                        tabIndex={-1}
                                        aria-hidden="true"
                                        onClick={() => toggleMilestone(milestone.id)}
                                    >
                                        {expandedMilestone === milestone.id ? '▼' : '▶'}
                                    </button>
                                </div>
                            </div>

                            {/* AP5 — inline difficulty-feedback panel after completion */}
                            {feedbackPromptId === milestone.id && milestone.completed && (
                                <div className="feedback-panel fade-in">
                                    <p className="feedback-prompt" id={`feedback-q-${milestone.id}`}>How was this milestone?</p>
                                    <div className="feedback-actions" role="group" aria-labelledby={`feedback-q-${milestone.id}`}>
                                        <button
                                            className="btn btn-feedback"
                                            disabled={feedbackSubmitting}
                                            onClick={() => submitFeedback(milestone, 'too_easy')}
                                        >
                                            😴 Too easy
                                        </button>
                                        <button
                                            className="btn btn-feedback"
                                            disabled={feedbackSubmitting}
                                            onClick={() => submitFeedback(milestone, 'just_right')}
                                        >
                                            👍 Just right
                                        </button>
                                        <button
                                            className="btn btn-feedback"
                                            disabled={feedbackSubmitting}
                                            onClick={() => submitFeedback(milestone, 'too_hard')}
                                        >
                                            🥵 Too hard
                                        </button>
                                    </div>
                                </div>
                            )}

                            {expandedMilestone === milestone.id && (
                                <div className="milestone-details" id={`milestone-details-${milestone.id}`}>
                                    <div className="milestone-description">
                                        <h4>What You'll Learn</h4>
                                        <p>{milestone.description}</p>
                                    </div>

                                    <div className="milestone-resources">
                                        <h4>Resources</h4>
                                        <div className="resource-list">
                                            {(milestone.resources || []).map((r, idx) => {
                                                const obj = parseResource(r);
                                                if (obj) {
                                                    const status = linkStatusOf(obj);
                                                    const meta = LINK_STATUS[status];
                                                    const content = (
                                                        <>
                                                            <span className="resource-type" aria-hidden="true">{TYPE_ICON[obj.type] || '📖'}</span>
                                                            <span className="resource-title">{obj.title}</span>
                                                            <span className={`link-status link-status--${status}`}>
                                                                <span aria-hidden="true">{meta.icon}</span> {meta.label}
                                                            </span>
                                                        </>
                                                    );
                                                    // Only an http(s) URL becomes a link (javascript:/data: would run).
                                                    if (!isHttpUrl(obj.url)) {
                                                        return (
                                                            <span key={idx} className={`resource-chip resource-chip--${status}`} title={meta.hint + checkedOn(obj)}>
                                                                {content}
                                                            </span>
                                                        );
                                                    }
                                                    return (
                                                        <a
                                                            key={idx}
                                                            href={isHttpUrl(obj.url) ? obj.url : undefined}
                                                            target="_blank"
                                                            rel="noopener noreferrer"
                                                            className={`resource-chip resource-chip--${status}`}
                                                            title={meta.hint + checkedOn(obj)}
                                                        >
                                                            {content}
                                                        </a>
                                                    );
                                                }
                                                return (
                                                    <span key={idx} className="resource-chip resource-chip--plain">
                                                        <span className="resource-type">📖</span>
                                                        <span>{r}</span>
                                                    </span>
                                                );
                                            })}
                                        </div>
                                        {(milestone.resources || []).some((r) => {
                                            const obj = parseResource(r);
                                            return obj && linkStatusOf(obj) !== 'verified';
                                        }) && (
                                            <p className="resource-disclaimer">
                                                Links are AI-suggested. The server checks each one; any not marked "Link checked" may be wrong.
                                            </p>
                                        )}
                                    </div>

                                    {/* AP8 — gated milestone completion via quiz. Signed-in users
                                        complete via quiz; signed-out fallback is the existing
                                        toggleComplete checkbox handler that's wired further up. */}
                                    {!milestone.completed && (
                                        <div style={{ marginTop: '1rem', display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap' }}>
                                            {user ? (
                                                <button
                                                    className="btn btn-primary"
                                                    onClick={() => setQuizForMilestoneId(milestone.id)}
                                                >
                                                    🎯 Take quiz to complete
                                                </button>
                                            ) : (
                                                <button className="btn btn-secondary" onClick={onSignIn}>
                                                    Sign in to take the comprehension quiz
                                                </button>
                                            )}
                                            <button
                                                className="btn btn-ghost"
                                                onClick={() => toggleComplete(milestone)}
                                                style={{ fontSize: '0.8rem', color: '#94a3b8', background: 'transparent', border: 'none', cursor: 'pointer' }}
                                                title="Skip the quiz and just mark complete"
                                            >
                                                or skip the quiz
                                            </button>
                                        </div>
                                    )}

                                    {/* AP23 — sub-task checklist (auto-completes the milestone when full). */}
                                    <MilestoneTasks
                                        milestoneId={milestone.id}
                                        initialTasks={milestone.tasks || []}
                                        signedIn={!!user}
                                        onSignIn={onSignIn}
                                        onMilestoneAutoToggle={({ completed, total_xp, streak_days }) => {
                                            setMilestones((prev) => prev.map((m) =>
                                                m.id === milestone.id ? { ...m, completed: !!completed } : m
                                            ));
                                            if (typeof total_xp === 'number') setTotalXp(total_xp);
                                            if (typeof streak_days === 'number') setStreakDays(streak_days);
                                        }}
                                    />

                                    {/* AP12 — per-milestone reflection field */}
                                    <MilestoneNotes
                                        milestoneId={milestone.id}
                                        signedIn={!!user}
                                        onSignIn={onSignIn}
                                    />
                                </div>
                            )}

                            {index < milestones.length - 1 && (
                                <div className="timeline-connector"></div>
                            )}
                        </div>
                    ))}
                </div>
            </div>

            {/* Floating Action Button */}
            <button className="fab btn btn-primary" onClick={onRefresh} title="Generate New Path">
                ✨ New Path
            </button>
        </div>
    );
};

export default LearningPath;
