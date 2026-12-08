import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

vi.mock('./services/adminService', () => ({ codeQualityService: { status: vi.fn(), ssoLink: vi.fn() } }))
import { codeQualityService } from './services/adminService'
import CodeQualityButton from './components/CodeQualityButton'

beforeEach(() => vi.clearAllMocks())

describe('CodeQualityButton', () => {
  it('is hidden when the portal is not connected', async () => {
    codeQualityService.status.mockResolvedValue({ enabled: false })
    const { container } = render(<CodeQualityButton />)
    await waitFor(() => expect(codeQualityService.status).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })

  it('opens the signed-in link in a new tab', async () => {
    codeQualityService.status.mockResolvedValue({ enabled: true })
    codeQualityService.ssoLink.mockResolvedValue({ url: 'http://portal/api/lms/sso-token?token=abc' })
    const tab = { location: { href: '' }, close: vi.fn() }
    vi.spyOn(window, 'open').mockReturnValue(tab)
    render(<CodeQualityButton />)
    await userEvent.click(await screen.findByRole('button', { name: /check code quality/i }))
    await waitFor(() => expect(tab.location.href).toBe('http://portal/api/lms/sso-token?token=abc'))
  })

  it('shows the error and closes the blank tab on failure', async () => {
    codeQualityService.status.mockResolvedValue({ enabled: true })
    codeQualityService.ssoLink.mockRejectedValue({ response: { data: { message: 'Not connected' } } })
    const tab = { location: {}, close: vi.fn() }
    vi.spyOn(window, 'open').mockReturnValue(tab)
    render(<CodeQualityButton />)
    await userEvent.click(await screen.findByRole('button', { name: /check code quality/i }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Not connected')
    expect(tab.close).toHaveBeenCalled()
  })
})
