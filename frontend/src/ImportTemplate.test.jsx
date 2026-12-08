import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ImportWizard from './components/ImportWizard'
import * as svc from './services/adminService'

vi.mock('./services/adminService', async () => {
  const actual = await vi.importActual('./services/adminService')
  return {
    ...actual,
    downloadFile: vi.fn().mockResolvedValue(undefined),
    batchService: { list: vi.fn() },
    ouService: { list: vi.fn().mockResolvedValue([]) },
    importService: { upload: vi.fn(), confirm: vi.fn() },
  }
})

const render_ = () => render(<MemoryRouter><ImportWizard type="problem_statements" title="Project Shelf bulk upload" /></MemoryRouter>)

describe('Project Shelf bulk upload template', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    svc.batchService.list.mockResolvedValue({ items: [{ id: 5, code: 'DSA11', name: 'DSA Batch 11' }], meta: {} })
  })

  it('downloads the plain template (with the domain reference sheet) when no batch is chosen', async () => {
    render_()
    await screen.findByRole('option', { name: /DSA11/ })
    await userEvent.click(screen.getByRole('button', { name: /excel/i }))
    await waitFor(() => expect(svc.downloadFile).toHaveBeenCalledWith('/problem-statements/template', { format: 'xlsx' }, 'problem_statements_template.xlsx'))
    expect(screen.getByText(/domains & subdomains/i)).toBeInTheDocument()
  })

  it('asks for the batch prefilled template when a batch is selected', async () => {
    render_()
    await screen.findByRole('option', { name: /DSA11/ })
    await userEvent.selectOptions(screen.getByLabelText(/prefill for a batch/i), '5')
    await userEvent.click(screen.getByRole('button', { name: /csv/i }))
    await waitFor(() => expect(svc.downloadFile).toHaveBeenCalledWith('/problem-statements/template', { format: 'csv', batch_id: '5' }, 'problem_statements_template.csv'))
  })
})
