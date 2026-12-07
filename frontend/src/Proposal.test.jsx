import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import MyProposal from './pages/student/MyProposal'

const mine = vi.hoisted(() => vi.fn())
const parseTemplate = vi.hoisted(() => vi.fn())
const draftPdf = vi.hoisted(() => vi.fn())
const pdf = vi.hoisted(() => vi.fn())
vi.mock('./services/adminService', async (orig) => ({
  ...(await orig()),
  proposalService: { mine, submit: vi.fn(), download: vi.fn(), parseTemplate, draftPdf, pdf },
}))

beforeEach(() => vi.clearAllMocks())

describe('student problem statement upload', () => {
  it('is disabled with an explanation once a project is allocated', async () => {
    mine.mockResolvedValue({ proposals: [], can_upload: false, has_project: true, blocked_reason: 'A project has already been allocated to you.' })
    render(<MyProposal />)
    expect(await screen.findByText(/project has already been allocated/i)).toBeInTheDocument()
    expect(screen.getByLabelText(/^Title/)).toBeDisabled()
    expect(screen.getByRole('button', { name: /submit for approval/i })).toBeDisabled()
  })

  it('is enabled when the student has no project', async () => {
    mine.mockResolvedValue({ proposals: [], can_upload: true, has_project: false, blocked_reason: null })
    render(<MyProposal />)
    await waitFor(() => expect(screen.getByLabelText(/^Title/)).toBeEnabled())
    expect(screen.getByRole('button', { name: /submit for approval/i })).toBeEnabled()
  })

  it('fills the text boxes from the uploaded template and keeps them editable', async () => {
    mine.mockResolvedValue({ proposals: [], can_upload: true, has_project: false, blocked_reason: null })
    parseTemplate.mockResolvedValue({ values: { title: 'Smart Attendance', difficulty: 'hard', estimated_duration: '4 weeks', description: '<p>Face recognition</p>', objectives: '<ul><li>Detect faces</li></ul>' }, filled: ['Title', 'Project description'], ignored_columns: [] })
    render(<MyProposal />)
    await waitFor(() => expect(screen.getByLabelText(/^Title/)).toBeEnabled())
    const file = new File(['x'], 'filled.xlsx')
    fireEvent.change(screen.getByLabelText('Upload filled project template'), { target: { files: [file] } })
    await waitFor(() => expect(parseTemplate).toHaveBeenCalledWith(file))
    await waitFor(() => expect(screen.getByLabelText(/^Title/)).toHaveValue('Smart Attendance'))
    expect(screen.getByLabelText('Difficulty level')).toHaveValue('hard')
    expect(screen.getByLabelText('Estimated duration')).toHaveValue('4 weeks')
    expect(await screen.findByText(/Filled from filled\.xlsx/)).toBeInTheDocument()
  })

  it('shows the server message when the template cannot be read', async () => {
    mine.mockResolvedValue({ proposals: [], can_upload: true, has_project: false, blocked_reason: null })
    parseTemplate.mockRejectedValue({ response: { data: { message: 'This file does not look like the project template.' } } })
    render(<MyProposal />)
    await waitFor(() => expect(screen.getByLabelText(/^Title/)).toBeEnabled())
    fireEvent.change(screen.getByLabelText('Upload filled project template'), { target: { files: [new File(['x'], 'bad.xlsx')] } })
    expect(await screen.findByText(/does not look like the project template/i)).toBeInTheDocument()
  })

  it('downloads the typed content as a PDF, and a submitted proposal as a PDF', async () => {
    const p = { id: 5, title: 'Old idea', status: 'pending', file: { name: 'x.md' }, datasets: [], data_collection: [], members: [] }
    mine.mockResolvedValue({ proposals: [p], can_upload: true, has_project: false, blocked_reason: null })
    render(<MyProposal />)
    await waitFor(() => expect(screen.getByLabelText(/^Title/)).toBeEnabled())
    const btn = screen.getByRole('button', { name: /download as pdf/i })
    expect(btn).toBeDisabled()                                         // nothing typed yet
    fireEvent.change(screen.getByLabelText(/^Title/), { target: { value: 'My idea' } })
    fireEvent.click(btn)
    await waitFor(() => expect(draftPdf).toHaveBeenCalledWith(expect.objectContaining({ title: 'My idea' })))
    fireEvent.click(screen.getByRole('button', { name: 'Download Old idea as PDF' }))
    await waitFor(() => expect(pdf).toHaveBeenCalledWith(p))
  })
})
