# Testlerin kullandığı örnek pencere; yalnızca gizli masaüstünde açılır (tests/hidden_desktop.py).
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$form = New-Object Windows.Forms.Form
$form.Text = 'NeuroX form denemesi'; $form.ClientSize = '520,420'; $form.Font = New-Object Drawing.Font 'Segoe UI', 10
function Add-Control($type, $text, $x, $y, $width) {
    $control = New-Object "Windows.Forms.$type"
    $control.Text = $text; $control.Location = "$x,$y"; $control.Width = $width
    $form.Controls.Add($control); $control
}
$status = Add-Control Label 'Hazır' 10 10 300
$save = Add-Control Button 'Kaydet' 10 40 120
$count = 0
$save.Add_Click({ $script:count++; $status.Text = "Kaydedildi: $script:count" })
$ask = Add-Control Button 'İletişim kutusu aç' 140 40 180
$ask.Add_Click({
    $answer = [Windows.Forms.MessageBox]::Show($form, 'Değişiklikler kaydedilsin mi?', 'Onay', 'YesNo')
    $status.Text = "Cevap: $answer"
})
$off = Add-Control Button 'Kapalı düğme' 330 40 120; $off.Enabled = $false
$check = Add-Control CheckBox 'Otomatik güncelle' 10 80 200
$text = Add-Control TextBox 'çığ öşü' 10 110 200; $text.AccessibleName = 'Ad'
$secret = Add-Control TextBox 'gizli123' 10 140 200; $secret.PasswordChar = '*'; $secret.AccessibleName = 'Parola'
$combo = Add-Control ComboBox '' 10 170 200; $combo.AccessibleName = 'Renk'; $combo.DropDownStyle = 'DropDownList'
[void]$combo.Items.AddRange(@('Kırmızı', 'Mavi', 'Yeşil')); $combo.SelectedIndex = 0
$list = Add-Control ListBox '' 230 80 200; $list.AccessibleName = 'Satırlar'; $list.Height = 90
[void]$list.Items.AddRange((1..30 | ForEach-Object { "Satır $_" }))
# Resmin içindeki yazılar UI Automation'da görünmez, yalnızca yazı tanımayla okunur.
$picture = New-Object Windows.Forms.PictureBox; $picture.Location = '10,210'; $picture.Size = '500,200'
$bitmap = New-Object Drawing.Bitmap 500, 200
$draw = [Drawing.Graphics]::FromImage($bitmap); $draw.Clear('White'); $draw.TextRenderingHint = 'ClearTypeGridFit'
$draw.DrawString('Ağ bağlantısı kesildi. Yeniden dene', (New-Object Drawing.Font 'Segoe UI', 10), [Drawing.Brushes]::Black, 10, 10)
$draw.DrawString('Güncelleştirmeleri denetle', (New-Object Drawing.Font 'Segoe UI', 12), [Drawing.Brushes]::Navy, 10, 50)
$picture.Image = $bitmap; $form.Controls.Add($picture)
[void]$form.ShowDialog()
